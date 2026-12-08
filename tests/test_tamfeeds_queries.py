"""Live checks against Tamfeeds (read-only). Run: python3 -m tests.test_tamfeeds_queries"""
import json

from backend.cli import load_org

org, box = load_org("tamfeeds")
CASES = [
    ("Lysine used in production, Nov 2026 (expect 10,731.05 kg)", {
        "model": "stock.move", "filters": [{"field": "state", "op": "=", "value": "done"},
                                           {"field": "product_id.name", "op": "ilike", "value": "lysine"},
                                           {"field": "location_dest_id.usage", "op": "=", "value": "production"},
                                           {"field": "date", "op": ">=", "value": "2026-11-01"},
                                           {"field": "date", "op": "<", "value": "2026-12-01"}],
        "group_by": ["product_id"], "measures": ["quantity:sum", "count"]}),
    ("Top 5 raw materials used, Nov 2026", {
        "model": "stock.move", "filters": [{"field": "state", "op": "=", "value": "done"},
                                           {"field": "location_dest_id.usage", "op": "=", "value": "production"},
                                           {"field": "date", "op": ">=", "value": "2026-11-01"},
                                           {"field": "date", "op": "<", "value": "2026-12-01"}],
        "group_by": ["product_id"], "measures": ["quantity:sum"], "order": "quantity:sum desc", "limit": 5}),
    ("Customer invoices by month, posted, excl. tax", {
        "model": "account.move", "filters": [{"field": "move_type", "op": "=", "value": "out_invoice"},
                                             {"field": "state", "op": "=", "value": "posted"},
                                             {"field": "invoice_date", "op": ">=", "value": "2026-10-01"}],
        "group_by": ["invoice_date:month"], "measures": ["amount_untaxed_signed:sum", "count"]}),
    ("Manufacturing orders done by month", {
        "model": "mrp.production", "filters": [{"field": "state", "op": "=", "value": "done"}],
        "group_by": ["date_finished:month"], "measures": ["count"], "limit": 6}),
    ("REJECT: invented field", {"model": "stock.move", "filters": [{"field": "kg_used", "op": ">", "value": 0}]}),
    ("REJECT: model outside modules", {"model": "hr.payslip", "group_by": ["employee_id"], "measures": ["count"]}),
    ("REJECT: bad date", {"model": "stock.move", "filters": [{"field": "date", "op": ">=", "value": "last month"}]}),
]
for title, plan in CASES:
    out, err = box.execute("run_query", plan)
    print("==", title)
    if err:
        print("  ", out)
        continue
    r = json.loads(out)
    print("  ", r["query"][:160])
    for row in r["rows"][:6]:
        print("    ", row)
    print("   totals:", r["totals"], "| see:", r["see_in_odoo"])
