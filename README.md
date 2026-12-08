# Tenrix Analyst (working name)

AI business analyst for Odoo. Learns a customer's modules and customisations (Model Atlas), answers questions with
figures computed from Odoo, never invented.

## Layout
- `backend/connectors/odoo_json2.py`  Odoo 19+ JSON-2 connector
- `backend/atlas/extract.py`          Model Atlas extractor (read-only)
- `backend/tools/`                    atlas_search, describe_model, run_query (validated against the Atlas)
- `backend/agent/analyst.py`          Claude tool loop with audit log and token usage
- `orgs/<id>.json`                    per-customer settings (no secrets)
- `tests/test_tamfeeds_queries.py`    live read-only checks

## Use
    python3 -m backend.atlas.extract ~/.tamfeeds_odoo_api stock,stock_account,stock_landed_costs,purchase_stock,mrp atlas_out
    python3 -m backend.cli tamfeeds search "landed cost per kg"
    python3 -m backend.cli tamfeeds query '{"model": "stock.move", "group_by": ["product_id"], "measures": ["quantity:sum"]}'
    .venv/bin/python -m backend.cli tamfeeds ask "How much Lysine did we use in November?"

Claude credentials: `ant auth login`, or ANTHROPIC_API_KEY, or a key in `~/.tenrix_anthropic_key` (mode 600).
