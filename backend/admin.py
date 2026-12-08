"""Tenrix admin commands for customer onboarding (until the admin console exists).
  python3 -m backend.admin invite "Company name" [contact]   -> prints the onboarding link to send the customer
  python3 -m backend.admin list                             -> all customers and where they are
  python3 -m backend.admin show <org>                       -> details and setup log
  python3 -m backend.admin review <org>                     -> go-live check: standard questions vs their Odoo
  python3 -m backend.admin approve <org>                    -> switch on + welcome message in every Ask Tenrix chat
  python3 -m backend.admin pause <org>                      -> stop answering (chats and history stay)"""
import json
import sys

from backend import platform
from backend.cli import analyst as make_analyst
from backend.cli import load_org

WELCOME = ("<p><b>Hello, I'm Tenrix Analyst</b>, your business analyst in Odoo. Ask me about {company}'s business in "
           "plain words, for example <i>How much did we sell last month?</i> or <i>Which customers owe us the most?</i></p>"
           "<p>I only read your data, I never change it. <b>/new</b> starts a fresh conversation, <b>/notes</b> shows what "
           "I remember about your preferences, <b>/help</b> shows examples.</p>")


def set_status(oid, status):
    cfg = json.load(open(platform.org_path(oid)))
    cfg["status"] = status
    platform.save_org_config(oid, cfg)
    platform.update(oid, status=status)
    return cfg


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    arg = sys.argv[2] if len(sys.argv) > 2 else ""
    if cmd == "invite":
        oid, link = platform.create_invite(arg, sys.argv[3] if len(sys.argv) > 3 else "")
        print(f"{oid}\n{link}")
    elif cmd == "list":
        for o in platform.all_orgs():
            print(f"{o['id']:<28} {o['status']:<11} {o['company'] or '':<30} {o['odoo_url'] or ''} {o['updated']}")
    elif cmd == "show":
        o = platform.get(arg)
        o["log"] = json.loads(o["log"] or "[]")
        o.pop("invite")
        print(json.dumps(o, indent=1))
    elif cmd == "review":
        from backend.onboarding import review
        org, box = load_org(arg)
        a = make_analyst(arg, org, box)
        print(f"Go-live check for {org['company']} ({', '.join(org.get('apps', []))})")
        results, usd = review.run(a, box.query.o, org)
        passed = sum(r["passed"] for r in results)
        print(f"\n{passed}/{len(results)} passed · about USD {usd:.2f}")
        for r in results:
            if not r["passed"]:
                print(f"\n--- {r['id']}: {r['question']}\nexpected {r['expected']}\n{r['answer'][:1500]}")
    elif cmd == "approve":
        cfg = set_status(arg, "live")
        platform.log(arg, "ready", "done", "Switched on")
        org, box = load_org(arg)
        for c in cfg.get("channels", []):
            box.query.o.call("discuss.channel", "message_post", ids=[c["channel"]], body=WELCOME.format(company=org["company"]),
                             body_is_html=True, message_type="comment", subtype_xmlid="mail.mt_comment",
                             author_id=org["odoo_bot_partner_id"])
        print(f"{arg} is live; welcome posted in {len(cfg.get('channels', []))} chats")
    elif cmd == "pause":
        set_status(arg, "paused")
        print(f"{arg} paused")
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
