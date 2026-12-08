"""Tool definitions given to Claude, and the dispatcher that runs them. Few tools, strict inputs."""
import json

from backend.tools.atlas import Atlas
from backend.tools.query import PlanError, QueryTool

TOOLS = [
    {
        "name": "atlas_search",
        "description": "Find which Odoo models and fields hold the data for a business question, by meaning "
                       "(e.g. 'raw material used in production', 'customer invoices', 'landed cost per kg'). "
                       "Returns candidate models with their matching fields, record counts and the menus staff use. "
                       "Call this first when you are not sure where data lives.",
        "input_schema": {"type": "object", "properties": {"query": {"type": "string", "description": "Business words to search for"}},
                         "required": ["query"]},
    },
    {
        "name": "describe_model",
        "description": "List the fields of one Odoo model (types, relations, selection values, custom fields) and the "
                       "automations that act on it. Use before writing a query so every field name is exact.",
        "input_schema": {"type": "object", "properties": {"model": {"type": "string", "description": "Technical model name, e.g. stock.move"}},
                         "required": ["model"]},
    },
    {
        "name": "run_query",
        "description": "Read figures from Odoo with a validated query plan. Two modes: (1) totals: give group_by and "
                       "measures, e.g. group_by ['product_id', 'date:month'], measures ['quantity:sum', 'count']; "
                       "(2) rows: give fields (fields of the model itself) and a limit. Filters may follow relations with dots "
                       "(product_id.name, location_dest_id.usage). Dates are YYYY-MM-DD; use >= start and < day after end. "
                       "Always filter on the right state (e.g. state = done for stock moves, state = posted for invoices). "
                       "Returns rows, overall totals, and the Odoo menus where staff can see the same data.",
        "input_schema": {
            "type": "object",
            "properties": {
                "model": {"type": "string"},
                "filters": {"type": "array", "items": {"type": "object", "properties": {
                    "field": {"type": "string"}, "op": {"type": "string", "description": "=, !=, >, >=, <, <=, in, not in, ilike, not ilike"},
                    "value": {}}, "required": ["field", "op", "value"]}},
                "group_by": {"type": "array", "items": {"type": "string"}, "description": "Fields of the model; dates as field:day|week|month|quarter|year"},
                "measures": {"type": "array", "items": {"type": "string"}, "description": "number_field:sum|avg|min|max, or 'count'"},
                "fields": {"type": "array", "items": {"type": "string"}, "description": "Row mode: fields to return"},
                "order": {"type": "string", "description": "e.g. 'quantity:sum desc' or 'date desc'"},
                "limit": {"type": "integer", "description": "Max rows/groups, default 50, max 200"},
            },
            "required": ["model"],
        },
    },
]


class ToolBox:
    def __init__(self, atlas: Atlas, odoo, deny_fields=()):
        self.atlas = atlas
        self.query = QueryTool(atlas, odoo, deny_fields)

    def execute(self, name: str, args: dict):
        """Returns (result_text, is_error)."""
        try:
            if name == "atlas_search":
                res = self.atlas.search(args.get("query", ""))
                if not res:
                    res = {"note": "No match. Try other words (English business terms) or describe_model on a likely model."}
            elif name == "describe_model":
                return self.atlas.describe_text(args.get("model", "")), False
            elif name == "run_query":
                res = self.query.run(args)
            else:
                return f"Unknown tool {name}", True
            return json.dumps(res, default=str, ensure_ascii=False), False
        except (PlanError, ValueError) as e:
            return f"Not run: {e}", True
