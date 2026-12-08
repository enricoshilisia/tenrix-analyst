"""The Atlas as the bot sees it: search by business meaning, describe a model, and validate field paths.
Everything the bot may query must be in the Atlas (the modules the customer enabled)."""
import json
import re

NOISE_PREFIXES = ("message_", "activity_", "website_", "access_", "rating_", "has_message", "my_activity")
NOISE_FIELDS = {"__last_update", "display_name", "create_uid", "write_uid", "write_date", "id"}
NUMERIC = {"integer", "float", "monetary"}
DATES = {"date", "datetime"}
REL = {"many2one", "one2many", "many2many"}


def _words(s):
    return [w for w in re.split(r"[^a-z0-9]+", (s or "").lower()) if len(w) > 1]


class Atlas:
    def __init__(self, data: dict):
        self.data = data
        self.models = {k: v for k, v in data["models"].items() if not v["volume"].get("technical")}
        by_model = {}
        for a in data.get("automations", []):
            by_model.setdefault(a["model"], []).append(a)
        self._autos_by_label = by_model

    @classmethod
    def load(cls, path):
        return cls(json.load(open(path)))

    # ---------- search ----------
    def search(self, query: str, limit: int = 8):
        q = set(_words(query))
        if not q:
            return []
        scored = []
        for name, m in self.models.items():
            hay_model = set(_words(name) + _words(m["label"]) + [w for p in m["menus"] for w in _words(p)])
            s = 3 * len(q & hay_model)
            hits = []
            for fname, f in m["fields"].items():
                if self._noise(fname):
                    continue
                words = set(_words(fname) + _words(f["label"]) + [w for v in f.get("selection", []) for w in _words(v[1])])
                k = len(q & words)
                if k:
                    hits.append((k + (1 if f["custom"] else 0), fname, f["label"]))
            s += sum(h[0] for h in sorted(hits, reverse=True)[:5])
            if s:
                vol = m["volume"].get("records") or 0
                scored.append((s + (1 if vol else 0), name, m["label"], vol, [h[1:] for h in sorted(hits, reverse=True)[:6]],
                               m["menus"][:2]))
        scored.sort(reverse=True)
        return [{"model": n, "label": lab, "records": vol, "matching_fields": [f"{a} ({b})" for a, b in hits], "menus": menus}
                for _, n, lab, vol, hits, menus in scored[:limit]]

    # ---------- describe ----------
    def _noise(self, fname):
        return fname in NOISE_FIELDS or fname.startswith(NOISE_PREFIXES)

    def describe(self, model: str, max_fields: int = 120):
        m = self.models.get(model)
        if not m:
            raise ValueError(f"Model {model} is not available. Use atlas_search to find the right model.")
        fields = []
        for fname, f in m["fields"].items():
            if self._noise(fname) or f["type"] in ("binary", "html") and not f["custom"]:
                continue
            item = {"name": fname, "label": f["label"], "type": f["type"]}
            if f.get("relation"):
                item["relation"] = f["relation"]
            if not f["stored"]:
                item["not_stored"] = True  # cannot filter/group reliably
            if f["custom"]:
                item["custom"] = True
            if f.get("selection"):
                item["values"] = f["selection"]
            if f.get("help"):
                item["help"] = f["help"][:200]
            fields.append(item)
        # stored, custom and relational fields first
        fields.sort(key=lambda x: (x.get("not_stored", False), not x.get("custom", False), x["type"] not in NUMERIC | DATES | REL, x["name"]))
        autos = [{"name": a["name"], "trigger": a["trigger"], "active": a["active"]} for a in self._autos_by_label.get(m["label"], [])]
        return {"model": model, "label": m["label"], "custom_model": m["custom_model"], "records": m["volume"].get("records"),
                "first_created": m["volume"].get("first_created"), "last_changed": m["volume"].get("last_changed"),
                "menus": m["menus"], "automations": autos, "fields": fields[:max_fields],
                "fields_omitted": max(0, len(fields) - max_fields)}

    def describe_text(self, model: str, max_fields: int = 150):
        """Compact form of describe() for the bot: one line per field. Standard Odoo help texts are left out (Claude knows
        standard Odoo); custom fields keep theirs because only the customer's setup explains them."""
        d = self.describe(model, max_fields=max_fields)
        short = {"many2one": "m2o", "one2many": "o2m", "many2many": "m2m", "selection": "sel", "monetary": "money"}
        vol = f"{d['records']:,} records" if isinstance(d["records"], int) else "records unknown"
        if d.get("first_created"):
            vol += f", {str(d['first_created'])[:10]} to {str(d['last_changed'])[:10]}"
        out = [f"{d['model']} \"{d['label']}\"{' (custom model)' if d['custom_model'] else ''} | {vol}"]
        if d["menus"]:
            out.append("Menus: " + "; ".join(d["menus"][:4]))
        if d["automations"]:
            out.append("Automations: " + "; ".join(f"{a['name']} ({a['trigger']}{'' if a['active'] else ', off'})" for a in d["automations"]))
        out.append("Fields (* = custom; name type [relation] \"label\" [= values]):")
        hidden = []
        for f in d["fields"]:
            if f.get("not_stored") and not f.get("custom"):
                hidden.append(f["name"])
                continue
            line = f"{'*' if f.get('custom') else ''}{f['name']} {short.get(f['type'], f['type'])}"
            if f.get("relation"):
                line += f" {f['relation']}"
            if f["label"].lower().replace(" ", "_") != f["name"]:
                line += f' "{f["label"]}"'
            if f.get("values"):
                line += " = " + ", ".join(f"{k}:{v}" if str(v).lower() != str(k).lower() else str(k) for k, v in f["values"][:15])
            if f.get("not_stored"):
                line += " (computed, cannot filter or group)"
            if f.get("custom") and f.get("help"):
                line += f" ({f['help'][:120]})"
            out.append(line)
        if hidden:
            out.append("Computed, cannot filter or group: " + ", ".join(hidden))
        if d["fields_omitted"]:
            out.append(f"({d['fields_omitted']} less common fields not shown)")
        return "\n".join(out)

    # ---------- validation ----------
    def field(self, model: str, path: str):
        """Resolve a dotted path (e.g. product_id.categ_id.name). Returns (final field dict, final model). Raises ValueError."""
        cur = model
        parts = path.split(".")
        for i, p in enumerate(parts):
            m = self.models.get(cur)
            if not m:
                raise ValueError(f"{'.'.join(parts[:i]) or cur}: model {cur} is outside the enabled modules")
            f = m["fields"].get(p)
            if not f:
                raise ValueError(f"{cur} has no field '{p}'. Use describe_model('{cur}') to see its fields.")
            if i < len(parts) - 1:
                if f["type"] not in REL:
                    raise ValueError(f"{cur}.{p} is not a relation, cannot follow '.{parts[i + 1]}'")
                if not f["stored"] and i == 0:
                    raise ValueError(f"{cur}.{p} is computed and not stored; it cannot be used in a filter path")
                cur = f["relation"]
        return f, cur

    def menus(self, model):
        return self.models.get(model, {}).get("menus", [])
