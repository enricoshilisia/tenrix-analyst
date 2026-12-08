"""Model Atlas extractor: reads an Odoo database's metadata for chosen modules (read-only) and builds a map of
models, fields, relations, customisations, automations, scheduled actions, menus, access and data volumes.

Usage: python3 -m backend.atlas.extract <credentials_file> <module[,module...]> [out_dir]
"""
import datetime
import json
import os
import sys

from backend.connectors.odoo_json2 import OdooError, OdooJson2

REL_TYPES = ("many2one", "one2many", "many2many")
# shared "hub" models: a custom model linked only through these is not pulled into a module's Atlas
HUBS = {"res.partner", "res.users", "res.company", "res.currency", "account.move", "account.move.line", "account.account",
        "account.journal", "uom.uom", "hr.employee", "mail.message", "ir.attachment"}
FIELD_KEYS = ["name", "field_description", "ttype", "relation", "relation_field", "required", "store", "readonly",
              "state", "compute", "depends", "related", "help", "model_id"]


def chunks(ids, n=500):
    for i in range(0, len(ids), n):
        yield ids[i:i + n]


class AtlasExtractor:
    def __init__(self, odoo: OdooJson2):
        self.o = odoo
        self.warnings = []

    def _safe(self, what, fn, default=None):
        try:
            return fn()
        except OdooError as e:
            self.warnings.append(f"{what}: {str(e)[:200]}")
            return default

    # ---------- which models ----------
    def models_for_modules(self, modules):
        xd = self.o.search_read("ir.model.data", [["module", "in", modules], ["model", "=", "ir.model"]],
                                ["res_id", "module"])
        ids = sorted({x["res_id"] for x in xd})
        models = self.o.search_read("ir.model", [["id", "in", ids], ["transient", "=", False]],
                                    ["model", "name", "state", "transient"])
        by_name = {m["model"]: m for m in models}
        # custom models (Studio / manual) linked to these models in either direction
        custom = self.o.search_read("ir.model", [["state", "=", "manual"], ["transient", "=", False]],
                                    ["model", "name", "state", "transient"])
        if custom:
            cust_names = [c["model"] for c in custom]
            core = [m for m in by_name if m not in HUBS]
            links = self.o.search_read(
                "ir.model.fields",
                ["|", "&", ["model", "in", cust_names], ["relation", "in", core],
                 "&", ["model", "in", core], ["relation", "in", cust_names]],
                ["model", "relation"])
            linked = {l["model"] for l in links} | {l["relation"] for l in links}
            for c in custom:
                if c["model"] in linked:
                    by_name[c["model"]] = c
        return by_name

    # ---------- per-model facts ----------
    def fields(self, model_ids):
        out = []
        for ch in chunks(model_ids, 50):
            out += self.o.search_read("ir.model.fields", [["model_id", "in", ch]], FIELD_KEYS)
        sel_fields = [f["id"] for f in out if f["ttype"] in ("selection",)] if out and "id" in out[0] else []
        return out

    def field_modules(self, field_ids):
        mods = {}
        for ch in chunks(field_ids):
            for x in self.o.search_read("ir.model.data", [["model", "=", "ir.model.fields"], ["res_id", "in", ch]],
                                        ["res_id", "module"]):
                mods.setdefault(x["res_id"], set()).add(x["module"])
        return mods

    def selections(self, field_ids):
        out = {}
        for ch in chunks(field_ids):
            for s in self.o.search_read("ir.model.fields.selection", [["field_id", "in", ch]],
                                        ["field_id", "value", "name"], order="sequence"):
                out.setdefault(s["field_id"][0], []).append([s["value"], s["name"]])
        return out

    def volume(self, model, field_names):
        try:
            n = self.o.count(model)
        except OdooError:
            return {"records": None, "technical": True}  # abstract / report helper: no data table to count
        first = last = None
        if n and "create_date" in field_names:
            f = self._safe(f"first {model}", lambda: self.o.search_read(model, [], ["create_date"], order="create_date asc", limit=1), [])
            l = self._safe(f"last {model}", lambda: self.o.search_read(model, [], ["write_date"], order="write_date desc", limit=1), [])
            first = f[0]["create_date"] if f else None
            last = l[0]["write_date"] if l else None
        return {"records": n, "first_created": first, "last_changed": last}

    # ---------- behaviour ----------
    def automations(self, model_ids):
        autos = self._safe("automations", lambda: self.o.search_read(
            "base.automation", [["model_id", "in", model_ids]],
            ["name", "model_id", "trigger", "trigger_field_ids", "on_change_field_ids", "filter_domain",
             "filter_pre_domain", "active", "action_server_ids"], context={"active_test": False}), []) or []
        act_ids = sorted({a for x in autos for a in x["action_server_ids"]})
        srv = self._safe("server actions", lambda: self.o.search_read(
            "ir.actions.server", ["|", ["model_id", "in", model_ids], ["id", "in", act_ids]],
            ["name", "model_id", "state", "code", "binding_model_id", "usage"]), []) or []
        crons = self._safe("crons", lambda: self.o.search_read(
            "ir.cron", [["model_id", "in", model_ids]],
            ["cron_name", "model_id", "interval_number", "interval_type", "active", "nextcall", "code"],
            context={"active_test": False}), []) or []
        return autos, srv, crons

    def surfaces(self, model_names):
        acts = self._safe("window actions", lambda: self.o.search_read(
            "ir.actions.act_window", [["res_model", "in", model_names]], ["name", "res_model", "domain", "context"]), []) or []
        menus = []
        if acts:
            refs = ["ir.actions.act_window,%d" % a["id"] for a in acts]
            menus = self._safe("menus", lambda: self.o.search_read(
                "ir.ui.menu", [["action", "in", refs]], ["complete_name", "action"]), []) or []
        reports = self._safe("reports", lambda: self.o.search_read(
            "ir.actions.report", [["model", "in", model_names]], ["name", "model", "report_name"]), []) or []
        return acts, menus, reports

    def security(self, model_ids):
        acc = self._safe("access", lambda: self.o.search_read(
            "ir.model.access", [["model_id", "in", model_ids]],
            ["model_id", "group_id", "perm_read", "perm_write", "perm_create", "perm_unlink"]), []) or []
        rules = self._safe("record rules", lambda: self.o.search_read(
            "ir.rule", [["model_id", "in", model_ids]], ["name", "model_id", "domain_force", "groups", "global"]), []) or []
        return acc, rules

    # ---------- build ----------
    def build(self, modules):
        started = datetime.datetime.now(datetime.timezone.utc)
        models = self.models_for_modules(modules)
        ir = self.o.search_read("ir.model", [["model", "in", list(models)]], ["model", "name", "state"])
        mid = {m["model"]: m["id"] for m in ir}
        ids = list(mid.values())
        flds = self.fields(ids)
        fmods = self.field_modules([f["id"] for f in flds])
        sels = self.selections([f["id"] for f in flds if f["ttype"] == "selection"])
        autos, srv, crons = self.automations(ids)
        acts, menus, reports = self.surfaces(list(mid))
        acc, rules = self.security(ids)

        atlas = {"source": self.o.url, "modules": modules, "extracted_at": started.isoformat(timespec="seconds"),
                 "models": {}, "edges": [], "automations": [], "server_actions": [], "scheduled": [],
                 "menus": [], "reports": [], "warnings": self.warnings}
        menu_by_act = {}
        for m in menus:
            menu_by_act.setdefault(int(m["action"].split(",")[1]), []).append(m["complete_name"])
        fnames_by_mid = {}
        for f in flds:
            fnames_by_mid.setdefault(f["model_id"][0], set()).add(f["name"])
        for name, m in sorted(models.items()):
            atlas["models"][name] = {"label": m["name"], "custom_model": m["state"] == "manual", "fields": {},
                                     "volume": self.volume(name, fnames_by_mid.get(mid.get(name), set())),
                                     "menus": [], "access": [], "rules": []}
        for f in flds:
            model = f["model_id"][1] if False else None
            owner = next((k for k, v in mid.items() if v == f["model_id"][0]), None)
            if owner not in atlas["models"]:
                continue
            custom = f["state"] == "manual" or f["name"].startswith("x_")
            entry = {"label": f["field_description"], "type": f["ttype"], "custom": custom,
                     "modules": sorted(fmods.get(f["id"], [])), "required": f["required"], "stored": f["store"]}
            if f["relation"]:
                entry["relation"] = f["relation"]
            if f.get("related"):
                entry["related"] = f["related"]
            if f.get("compute"):
                entry["compute_code"] = f["compute"]
                entry["depends"] = f.get("depends")
            if f.get("help"):
                entry["help"] = f["help"]
            if f["id"] in sels:
                entry["selection"] = sels[f["id"]]
            atlas["models"][owner]["fields"][f["name"]] = entry
            if f["ttype"] in REL_TYPES and f["relation"]:
                atlas["edges"].append({"from": owner, "field": f["name"], "type": f["ttype"], "to": f["relation"],
                                       "custom": custom, "inside": f["relation"] in atlas["models"]})
        for a in acts:
            for path in menu_by_act.get(a["id"], []):
                atlas["models"][a["res_model"]]["menus"].append(path)
        for x in acc:
            mname = next((k for k, v in mid.items() if v == x["model_id"][0]), None)
            perms = "".join(p[5].upper() if x[p] else "-" for p in ("perm_read", "perm_write", "perm_create", "perm_unlink"))
            atlas["models"][mname]["access"].append([x["group_id"][1] if x["group_id"] else "Everyone", perms])
        for r in rules:
            mname = next((k for k, v in mid.items() if v == r["model_id"][0]), None)
            atlas["models"][mname]["rules"].append({"name": r["name"], "domain": r["domain_force"], "global": r["global"]})
        srv_by_id = {s["id"]: s for s in srv}
        for a in autos:
            atlas["automations"].append({
                "name": a["name"], "model": a["model_id"][1], "trigger": a["trigger"], "active": a["active"],
                "filter": a["filter_domain"], "before_filter": a["filter_pre_domain"],
                "actions": [{"name": srv_by_id[i]["name"], "type": srv_by_id[i]["state"], "code": srv_by_id[i].get("code")}
                            for i in a["action_server_ids"] if i in srv_by_id]})
        used = {i for a in autos for i in a["action_server_ids"]}
        for s in srv:
            if s["id"] not in used and s.get("usage") != "base_automation":
                atlas["server_actions"].append({"name": s["name"], "model": s["model_id"][1] if s["model_id"] else None,
                                                "type": s["state"], "button_or_menu": bool(s["binding_model_id"]),
                                                "code": s.get("code")})
        for c in crons:
            atlas["scheduled"].append({"name": c["cron_name"], "model": c["model_id"][1], "every": f'{c["interval_number"]} {c["interval_type"]}',
                                       "active": c["active"], "next": c["nextcall"], "code": c.get("code")})
        atlas["reports"] = [{"name": r["name"], "model": r["model"]} for r in reports]
        atlas["stats"] = {
            "models": len(atlas["models"]),
            "technical_models": sum(1 for m in atlas["models"].values() if m["volume"].get("technical")),
            "custom_models": sum(1 for m in atlas["models"].values() if m["custom_model"]),
            "fields": sum(len(m["fields"]) for m in atlas["models"].values()),
            "custom_fields": sum(1 for m in atlas["models"].values() for f in m["fields"].values() if f["custom"]),
            "relations": len(atlas["edges"]),
            "automations": len(atlas["automations"]),
            "server_actions": len(atlas["server_actions"]),
            "scheduled_actions": len(atlas["scheduled"]),
            "reports": len(atlas["reports"]),
            "api_calls": self.o.calls,
            "seconds": round((datetime.datetime.now(datetime.timezone.utc) - started).total_seconds(), 1),
        }
        return atlas


def to_markdown(atlas):
    s = atlas["stats"]
    L = [f"# Model Atlas: {', '.join(atlas['modules'])}", "",
         f"Source {atlas['source']} · extracted {atlas['extracted_at']}", "",
         f"{s['models']} models ({s['custom_models']} custom) · {s['fields']} fields ({s['custom_fields']} custom) · "
         f"{s['relations']} relations · {s['automations']} automations · {s['server_actions']} other server actions · "
         f"{s['scheduled_actions']} scheduled actions · {s['reports']} reports", ""]
    active = sorted(atlas["models"].items(), key=lambda kv: -(kv[1]["volume"]["records"] or 0))
    L += ["## Models by data volume", "", "| Model | Label | Records | Custom fields | Menus |", "|---|---|---|---|---|"]
    for name, m in active:
        if m["volume"].get("technical"):
            continue
        cf = [k for k, f in m["fields"].items() if f["custom"]]
        L.append(f"| `{name}`{' (custom)' if m['custom_model'] else ''} | {m['label']} | {m['volume']['records'] if m['volume']['records'] is not None else '?'} | "
                 f"{len(cf)} | {'; '.join(m['menus'][:2])} |")
    L += ["", "## Customisations (custom fields)", ""]
    for name, m in active:
        cf = [(k, f) for k, f in m["fields"].items() if f["custom"]]
        if cf:
            L.append(f"**{m['label']}** (`{name}`)")
            for k, f in cf:
                extra = f" → {f['relation']}" if f.get("relation") else ""
                extra += " (computed)" if f.get("compute_code") else ""
                L.append(f"- `{k}` {f['label']} [{f['type']}{extra}]")
            L.append("")
    L += ["## Automations", ""]
    for a in sorted(atlas["automations"], key=lambda x: x["model"]):
        L.append(f"- **{a['name']}** on {a['model']} · trigger `{a['trigger']}`{'' if a['active'] else ' · INACTIVE'}")
    L += ["", "## Scheduled actions", ""]
    for c in atlas["scheduled"]:
        L.append(f"- **{c['name']}** ({c['model']}) every {c['every']}{'' if c['active'] else ' · INACTIVE'}")
    L += ["", "## Buttons and other server actions", ""]
    for x in atlas["server_actions"]:
        L.append(f"- {x['name']} ({x['model']}){' · button/menu' if x['button_or_menu'] else ''}")
    if atlas["warnings"]:
        L += ["", "## Could not read", ""] + [f"- {w}" for w in atlas["warnings"]]
    return "\n".join(L) + "\n"


def main():
    cred, mods = sys.argv[1], sys.argv[2].split(",")
    out_dir = sys.argv[3] if len(sys.argv) > 3 else "atlas_out"
    atlas = AtlasExtractor(OdooJson2.from_file(os.path.expanduser(cred))).build(mods)
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.join(out_dir, "atlas_" + "_".join(mods))
    json.dump(atlas, open(base + ".json", "w"), indent=1, default=str)
    open(base + ".md", "w").write(to_markdown(atlas))
    print(json.dumps(atlas["stats"]), "\n", base + ".md")


if __name__ == "__main__":
    main()
