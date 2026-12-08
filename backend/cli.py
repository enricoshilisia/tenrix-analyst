"""Command-line use while building.
  python3 -m backend.cli tamfeeds ask "How much Lysine did we use in November?"
  python3 -m backend.cli tamfeeds query '{"model": "stock.move", ...}'      (runs a plan without Claude)
  python3 -m backend.cli tamfeeds search "landed cost per kg"
"""
import json
import os
import sys

from backend.connectors.odoo_json2 import OdooJson2
from backend.tools.atlas import Atlas
from backend.tools.registry import ToolBox


def load_org(org_id):
    from backend import platform
    path = f"orgs/{org_id}.json" if os.path.exists(f"orgs/{org_id}.json") else platform.org_path(org_id)
    org = json.load(open(path))
    odoo = OdooJson2.from_file(os.path.expanduser(org["odoo_credentials_file"]))
    box = ToolBox(Atlas.load(org["atlas_file"]), odoo, org.get("deny_fields", []))
    return org, box


def analyst(org_id, org, box):
    import anthropic
    from backend.agent.analyst import Analyst
    from backend.store import Store
    key_file = os.path.expanduser("~/.tenrix_anthropic_key")
    client = anthropic.Anthropic(api_key=open(key_file).read().strip()) if (
        not os.environ.get("ANTHROPIC_API_KEY") and os.path.exists(key_file)) else anthropic.Anthropic()
    return Analyst(box, org, Store(f"data/{org_id}.db"), f"audit/{org_id}.jsonl", client=client)


def main():
    """ask "<question>" [conv_id] | convs | memory | pending | approve <id> | reject <id> | search/describe/query <arg>"""
    org_id, cmd = sys.argv[1], sys.argv[2]
    arg = sys.argv[3] if len(sys.argv) > 3 else ""
    user = os.environ.get("TENRIX_USER", os.environ.get("USER", "cli"))
    org, box = load_org(org_id)
    if cmd == "search":
        print(box.execute("atlas_search", {"query": arg})[0])
    elif cmd == "describe":
        print(box.execute("describe_model", {"model": arg})[0])
    elif cmd == "query":
        out, err = box.execute("run_query", json.loads(arg))
        print(("ERROR " if err else "") + out)
    elif cmd == "ask":
        a = analyst(org_id, org, box)
        rec = a.ask(arg, user=user, conv_id=sys.argv[4] if len(sys.argv) > 4 else None)
        print(rec["answer"])
        print("\n---", json.dumps({"conversation": rec["conversation"], "tools": [c["tool"] for c in rec["tools"]],
                                    "usage": rec["usage"], "context_tokens": rec["context_tokens"], "seconds": rec["seconds"]}))
    else:
        from backend.store import Store
        st = Store(f"data/{org_id}.db")
        if cmd == "convs":
            for c in st.conversations(user):
                print(c)
        elif cmd == "memory":
            print(st.active_memory(user))
        elif cmd == "pending":
            print(st.pending_memory())
        elif cmd in ("approve", "reject"):
            st.decide(int(arg), cmd == "approve", user)
            print("done")


if __name__ == "__main__":
    main()
