"""run_query: Claude proposes a small query plan; we validate it against the Atlas and run it through Odoo's API with
the connection's (later: the asking user's) permissions. Code computes every number; Claude only explains them."""
import datetime

from backend.connectors.odoo_json2 import OdooError
from backend.tools.atlas import DATES, NUMERIC, REL, Atlas

OPS = {"=", "!=", ">", ">=", "<", "<=", "in", "not in", "ilike", "not ilike", "=like", "child_of"}
AGGS = {"sum", "avg", "min", "max"}
GRANULARITY = {"day", "week", "month", "quarter", "year"}
MAX_ROWS = 200


class PlanError(ValueError):
    pass


def _clean(v):
    if isinstance(v, list) and len(v) == 2 and isinstance(v[0], int) and isinstance(v[1], str):
        return v[1]  # many2one -> display name
    if isinstance(v, list) and len(v) == 2 and isinstance(v[1], str) and isinstance(v[0], str):
        return v[1]  # date group -> "November 2026"
    return v


class QueryTool:
    def __init__(self, atlas: Atlas, odoo, deny_fields=()):
        self.atlas = atlas
        self.o = odoo
        self.deny = set(deny_fields)  # e.g. {"hr.employee.wage"} per organisation

    # ---------- validation ----------
    def validate(self, plan: dict):
        model = plan.get("model")
        if model not in self.atlas.models:
            raise PlanError(f"Unknown or disabled model '{model}'. Use atlas_search first.")
        domain = []
        for f in plan.get("filters", []):
            path, op, val = f.get("field"), f.get("op", "="), f.get("value")
            if op not in OPS:
                raise PlanError(f"Operator '{op}' not allowed. Use one of {sorted(OPS)}")
            fd, owner = self._check(model, path)
            if fd["type"] in DATES and isinstance(val, str):
                try:
                    datetime.date.fromisoformat(val[:10])
                except ValueError:
                    raise PlanError(f"{path}: dates must be YYYY-MM-DD, got '{val}'")
            if op in ("in", "not in") and not isinstance(val, list):
                raise PlanError(f"{path} {op}: value must be a list")
            domain.append([path, op, val])
        group_by = []
        for g in plan.get("group_by", []):
            base, _, gran = g.partition(":")
            fd, _ = self._check(model, base, top_level=True)
            if not fd["stored"]:
                raise PlanError(f"Cannot group by {base}: it is not stored")
            if gran:
                if fd["type"] not in DATES or gran not in GRANULARITY:
                    raise PlanError(f"{g}: date grouping needs a date field and one of {sorted(GRANULARITY)}")
            elif fd["type"] in DATES:
                g = f"{base}:month"
            group_by.append(g)
        measures = []
        for ms in plan.get("measures", []):
            if ms in ("count", "__count"):
                measures.append("__count")
                continue
            base, _, agg = ms.partition(":")
            agg = agg or "sum"
            fd, _ = self._check(model, base, top_level=True)
            if fd["type"] not in NUMERIC or agg not in AGGS or not fd["stored"]:
                raise PlanError(f"Measure {ms}: needs a stored number field and one of {sorted(AGGS)}")
            measures.append(f"{base}:{agg}")
        fields = []
        for fn in plan.get("fields", []):
            fd, _ = self._check(model, fn, top_level=True)
            fields.append(fn)
        if not group_by and not fields:
            fields = ["display_name"]
        limit = min(int(plan.get("limit") or 50), MAX_ROWS)
        order = plan.get("order")
        if order:
            key = order.split()[0]
            allowed = set(measures) | set(group_by) | set(fields) | {"__count", "id", "date", "create_date"}
            if key not in allowed and key.split(":")[0] not in self.atlas.models[model]["fields"]:
                raise PlanError(f"Order by '{key}' must be a measure, a grouping or a field")
        return {"model": model, "domain": domain, "group_by": group_by, "measures": measures or ["__count"],
                "fields": fields, "limit": limit, "order": order}

    def _check(self, model, path, top_level=False):
        if not path:
            raise PlanError("Empty field name")
        if top_level and "." in path:
            raise PlanError(f"{path}: grouping, measures and output fields must be fields of {model} itself")
        try:
            fd, owner = self.atlas.field(model, path)
        except ValueError as e:
            raise PlanError(str(e))
        last = path.split(".")[-1]
        if f"{owner}.{last}" in self.deny:
            raise PlanError(f"{owner}.{last} is not available to the assistant in this organisation")
        return fd, owner

    # ---------- explain ----------
    def describe_plan(self, v):
        label = self.atlas.models[v["model"]]["label"]
        parts = [f"{label} ({v['model']})"]
        if v["domain"]:
            parts.append("where " + "; ".join(f"{p} {o} {val}" for p, o, val in v["domain"]))
        if v["group_by"]:
            parts.append("grouped by " + ", ".join(v["group_by"]))
            parts.append("measuring " + ", ".join("record count" if m == "__count" else m for m in v["measures"]))
        return ", ".join(parts)

    # ---------- run ----------
    def run(self, plan: dict):
        v = self.validate(plan)
        try:
            if v["group_by"]:
                body = {"domain": v["domain"], "groupby": v["group_by"], "aggregates": v["measures"], "limit": v["limit"]}
                if v["order"]:
                    body["order"] = v["order"]
                raw = self.o.call(v["model"], "formatted_read_group", **body)
                rows = [{k: _clean(val) for k, val in r.items() if k != "__extra_domain"} for r in raw]
                total = None
                if any(m != "__count" for m in v["measures"]) or True:
                    t = self.o.call(v["model"], "formatted_read_group", domain=v["domain"], groupby=[], aggregates=v["measures"])
                    total = {k: val for k, val in (t[0] if t else {}).items() if k != "__extra_domain"}
            else:
                raw = self.o.search_read(v["model"], v["domain"], v["fields"], order=v["order"], limit=v["limit"])
                rows = [{k: _clean(val) for k, val in r.items()} for r in raw]
                total = {"__count": self.o.count(v["model"], v["domain"])}
        except OdooError as e:
            raise PlanError(f"Odoo refused the query: {str(e)[:300]}")
        return {"query": self.describe_plan(v), "rows": rows, "rows_returned": len(rows),
                "truncated": len(rows) >= v["limit"], "totals": total,
                "see_in_odoo": self.atlas.menus(v["model"])[:2]}
