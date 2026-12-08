"""The setup job started from the onboarding page: map the data, set up the chat in Odoo, write the org config,
then wait for Tenrix to review and approve (python3 -m backend.admin review / approve)."""
import json
import os
import threading
import traceback

from backend import platform
from backend.atlas.extract import AtlasExtractor
from backend.connectors.odoo_json2 import OdooJson2
from backend.onboarding.odoo_setup import APPS, OdooSetup, SetupError, available_apps, connect, fiscal_year

STEPS = [("check", "Checking your Odoo"), ("map", "Learning how your data is organised"),
         ("chat", "Setting up the Ask Tenrix chats"), ("ready", "Final checks by Tenrix")]


def odoo_for(oid):
    return OdooJson2.from_file(platform.key_path(oid))


def start(oid, app_codes, user_ids):
    platform.reset_log(oid)
    platform.update(oid, status="setting_up", apps=json.dumps({"apps": app_codes, "users": user_ids}))
    threading.Thread(target=_run, args=(oid, app_codes, user_ids), daemon=True).start()


def _run(oid, app_codes, user_ids):
    step = "check"
    try:
        url, key, *db = open(platform.key_path(oid)).read().split()
        platform.log(oid, step, "running")
        o, info = connect(url, key, db[0] if db else None)
        s = OdooSetup(o, info, oid)
        s.check_ready()
        apps = [a for a in available_apps(o) if a["code"] in app_codes]
        if not apps:
            raise SetupError("Please choose at least one area for Tenrix Analyst to read.")
        platform.log(oid, step, "done", f"Odoo {info['version']}, {info['company']}")

        step = "map"
        platform.log(oid, step, "running", "This takes a few minutes for a large Odoo.")
        modules = sorted({m for a in apps for m in a["modules"]})
        atlas = AtlasExtractor(o).build(modules)
        os.makedirs(os.path.dirname(platform.atlas_path(oid)), exist_ok=True)
        json.dump(atlas, open(platform.atlas_path(oid), "w"), indent=1, default=str)
        platform.log(oid, step, "done", f"{len(atlas['models'])} kinds of records mapped")

        step = "chat"
        platform.log(oid, step, "running")
        s.field()
        ui = s.ui_action()
        chans = s.channels(user_ids)
        if not chans:
            raise SetupError("Please choose at least one person who will use Tenrix Analyst.")
        s.trigger([c["channel"] for c in chans])
        s.test_ui(ui, chans[0]["channel"])
        cfg = {
            "id": oid, "company": info["company"], "currency": info["currency"], "fiscal_year": fiscal_year(o),
            "odoo_credentials_file": platform.key_path(oid), "atlas_file": platform.atlas_path(oid), "deny_fields": [],
            "extra": "", "odoo_bot_partner_id": info["partner_id"], "odoo_chat_ui_action_id": ui, "channels": chans,
            "apps": [a["label"] for a in apps], "status": "review"}
        old = _old_config(oid)
        if old.get("status") == "live":
            cfg["status"] = "live"  # re-running setup (e.g. adding users) keeps a live org live
        cfg["extra"] = old.get("extra", "")
        platform.save_org_config(oid, cfg)
        platform.log(oid, step, "done", f"{len(chans)} chats ready")

        platform.log(oid, "ready", "running", "Tenrix checks answers on your data before switching it on, usually the "
                                               "same working day.")
        platform.update(oid, status=cfg["status"], company=info["company"], odoo_url=info["url"], odoo_db=info["db"],
                        odoo_version=info["version"], error=None)
    except SetupError as e:
        platform.log(oid, step, "failed", str(e))
        platform.update(oid, status="failed", error=str(e))
    except Exception as e:  # unexpected: show a plain message, keep the details for Tenrix
        traceback.print_exc()
        platform.log(oid, step, "failed", "Something went wrong on our side. Tenrix has been notified; you can also try again.")
        platform.update(oid, status="failed", error=f"{type(e).__name__}: {e}")


def _old_config(oid):
    try:
        return json.load(open(platform.org_path(oid)))
    except (FileNotFoundError, ValueError):
        return {}


APP_LABELS = {c: lab for c, lab, _ in APPS}
