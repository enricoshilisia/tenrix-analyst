"""Odoo Discuss bridge. Each user has a private "Ask Tenrix" channel (x_tenrix = True). An Odoo automation calls our
webhook when a message arrives; we read the new messages through the API, answer them with that user's conversation
and memory, and post the answer back as the "Tenrix Analyst" contact (a contact, not a user: no extra licence).

Commands typed in the channel: /new (start a fresh conversation), /notes (show saved notes), /help."""
import datetime
import html
import re
import threading
import time
import traceback

import markdown

from backend.connectors.odoo_json2 import OdooError

_locks = {}
_locks_guard = threading.Lock()

HELP = ("Ask me about your business in plain words, e.g. <i>How much Lysine did we use last month?</i> or "
        "<i>Top 5 customers this quarter vs last quarter</i>.<br/>"
        "<b>/new</b> start a fresh conversation · <b>/notes</b> what I remember about your preferences")


def _lock(key):
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def html_to_text(body):
    t = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", body or "", flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    return html.unescape(t).strip()


NUM_CELL = re.compile(r"^[\s+\-−(]*(KES\s*)?[\d][\d,.\s]*(%|kg|M|K)?\)?(\s*\([+\-−]?[\d.,]+%?\))?\s*$")
TH = "padding:5px 8px;background-color:#eef1f4;border-bottom:2px solid #d0d7de;white-space:nowrap;font-weight:600;"
TD = "padding:5px 8px;border-bottom:1px solid #eaeef2;vertical-align:top;"


def _cells(row):
    return re.findall(r"<(t[hd])([^>]*)>(.*?)</t[hd]>", row, flags=re.S)


def _is_num(cell_html):
    t = re.sub(r"<[^>]+>", "", cell_html).strip()
    return bool(t) and bool(NUM_CELL.match(t))


def style_table(tbl):
    rows = re.findall(r"<tr>(.*?)</tr>", tbl, flags=re.S)
    if not rows:
        return tbl
    body = [_cells(r) for r in rows[1:]]
    ncol = max(len(c) for c in [_cells(rows[0])] + body)
    numeric = []
    for i in range(ncol):
        vals = [c[i][2] for c in body if i < len(c) and re.sub(r"<[^>]+>", "", c[i][2]).strip()]
        numeric.append(bool(vals) and sum(_is_num(v) for v in vals) >= 0.6 * len(vals))
    out = []
    for ri, r in enumerate(rows):
        cells = []
        for i, (tag, _attrs, inner) in enumerate(_cells(r)):
            num = i < ncol and numeric[i]
            inner = re.sub(r"(\d{1,3}(?:,\d{3})+)\.00\b", r"\1", inner)  # whole shillings
            align = "text-align:right;white-space:nowrap;" if num else "text-align:left;"
            style = (TH if tag == "th" else TD) + align
            if tag == "td" and ri % 2 == 0:
                style += "background-color:#f8fafc;"
            if tag == "td" and re.match(r"\s*<strong>", inner):
                style += "border-top:2px solid #d0d7de;"
            cells.append(f'<{tag} style="{style}">{inner}</{tag}>')
        out.append("<tr>" + "".join(cells) + "</tr>")
    first, rest = out[0], out[1:]
    return ('<table style="border-collapse:collapse;font-size:12.5px;margin:6px 0;width:auto">'
            f"<thead>{first}</thead><tbody>{''.join(rest)}</tbody></table>")


def md_to_html(text):
    h = markdown.markdown(text, extensions=["tables", "sane_lists"])
    return re.sub(r"<table>.*?</table>", lambda m: style_table(m.group(0)), h, flags=re.S)


STATUS_AFTER = 5      # seconds of thinking before a status message appears
TYPING_EVERY = 15     # re-send "is typing" so Odoo does not drop it
FRIENDLY = {"account.move.line": "accounting entries", "account.move": "invoices and bills", "stock.move": "stock moves",
            "stock.move.line": "stock moves", "mrp.production": "manufacturing orders", "purchase.order": "purchase orders",
            "purchase.order.line": "purchase order lines", "product.product": "products", "product.template": "products",
            "res.partner": "customers and suppliers", "stock.quant": "stock on hand", "stock.picking": "transfers",
            "mrp.bom": "bills of materials", "stock.landed.cost": "landed costs"}
MONTHS = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _day(v):
    try:
        y, m, d = str(v)[:10].split("-")
        return f"{int(d)} {MONTHS[int(m)]} {y}"
    except (ValueError, IndexError):
        return str(v)


class Feedback:
    """What the user sees while the analyst works: typing indicator at once, a status line after a few seconds that
    follows the steps, removed when the answer is posted."""

    def __init__(self, bridge, ch):
        self.b, self.ch = bridge, ch
        self.started = time.time()
        self.text = "Working on it..."
        self.status_id = None
        self.shown = None
        self.done = threading.Event()
        self._lock = threading.Lock()
        self.b.ui(ch, "typing", tenrix_on=True)
        threading.Thread(target=self._loop, daemon=True).start()

    def step(self, text):
        with self._lock:
            self.text = text
        self._refresh()

    def _refresh(self):
        with self._lock:
            if self.done.is_set() or time.time() - self.started < STATUS_AFTER or self.text == self.shown:
                return
            text = self.text
            self.shown = text
            if self.status_id is None:
                r = self.b.post(self.ch, f"<p><i>{html.escape(text)}</i></p>")
                self.status_id = r[0] if isinstance(r, list) else r
            else:
                self.b.ui(self.ch, "update", tenrix_msg=self.status_id, tenrix_body=text)

    def _loop(self):
        last_typing = time.time()
        while not self.done.wait(1):
            try:
                self._refresh()
                if time.time() - last_typing > TYPING_EVERY:
                    self.b.ui(self.ch, "typing", tenrix_on=True)
                    last_typing = time.time()
            except Exception:
                traceback.print_exc()

    def finish(self):
        self.done.set()
        with self._lock:
            sid = self.status_id
        try:
            if sid:
                self.b.ui(self.ch, "update", tenrix_msg=sid, tenrix_delete=True)
            self.b.ui(self.ch, "typing", tenrix_on=False)
        except Exception:
            traceback.print_exc()


class DiscussBridge:
    def __init__(self, org, odoo, analyst, bot_partner_id):
        self.org = org
        self.o = odoo
        self.analyst = analyst
        self.bot = bot_partner_id
        st = analyst.store.db
        st.execute("CREATE TABLE IF NOT EXISTS channel_state (channel_id INTEGER PRIMARY KEY, last_msg INTEGER, conv_id TEXT)")
        st.commit()

    # ---------- state ----------
    def _state(self, ch):
        r = self.analyst.store.db.execute("SELECT last_msg, conv_id FROM channel_state WHERE channel_id = ?", (ch,)).fetchone()
        return (r[0], r[1]) if r else (None, None)

    def _save(self, ch, last_msg, conv_id):
        self.analyst.store.db.execute("INSERT INTO channel_state VALUES (?,?,?) ON CONFLICT(channel_id) DO UPDATE SET "
                                      "last_msg = excluded.last_msg, conv_id = excluded.conv_id", (ch, last_msg, conv_id))
        self.analyst.store.db.commit()

    # ---------- Odoo I/O ----------
    def post(self, ch, html_body):
        return self.o.call("discuss.channel", "message_post", ids=[ch], body=html_body, body_is_html=True,
                           message_type="comment", subtype_xmlid="mail.mt_comment", author_id=self.bot)

    def ui(self, ch, op, **ctx):
        """typing indicator / status message changes through the 'Tenrix Analyst: chat UI' server action in Odoo"""
        aid = self.org.get("odoo_chat_ui_action_id")
        if aid:
            self.o.call("ir.actions.server", "run", ids=[aid], context=dict(
                ctx, active_model="discuss.channel", active_id=ch, active_ids=[ch], tenrix_op=op))

    def progress_text(self, tool, args):
        atlas = self.analyst.tools.atlas
        if tool == "atlas_search":
            return "Finding where this data lives..."
        model = args.get("model", "")
        label = FRIENDLY.get(model) or atlas.models.get(model, {}).get("label", "the data").lower()
        if tool == "describe_model":
            return f"Checking {label}..."
        if tool == "run_query":
            frm = to = None
            for f in args.get("filters", []):
                if f.get("op") in (">=", ">") and isinstance(f.get("value"), str) and f["value"][:2] == "20":
                    frm = f["value"]
                if f.get("op") in ("<", "<=") and isinstance(f.get("value"), str) and f["value"][:2] == "20":
                    to = f["value"]
                    if f["op"] == "<":  # exclusive end: show the last day included
                        try:
                            to = (datetime.date.fromisoformat(to[:10]) - datetime.timedelta(days=1)).isoformat()
                        except ValueError:
                            pass
            period = f" from {_day(frm)}" if frm else ""
            period += (f" to {_day(to)}" if frm else f" up to {_day(to)}") if to else ""
            return f"Reading {label}{period}..."
        if tool in ("remember", "forget"):
            return "Updating your notes..."
        return "Working on it..."

    def _user_for(self, partner_id):
        u = self.o.search_read("res.users", [["partner_id", "=", partner_id], ["share", "=", False]], ["id", "name"], limit=1)
        return u[0] if u else None

    # ---------- main ----------
    def handle(self, ch):
        with _lock((self.org["id"], ch)):
            chan = self.o.search_read("discuss.channel", [["id", "=", ch], ["x_tenrix", "=", True]], ["id"], limit=1)
            if not chan:
                return
            last, conv = self._state(ch)
            dom = [["model", "=", "discuss.channel"], ["res_id", "=", ch], ["message_type", "=", "comment"],
                   ["author_id", "!=", self.bot]]
            if last:
                dom.append(["id", ">", last])
            msgs = self.o.search_read("mail.message", dom, ["id", "body", "author_id"], order="id asc", limit=None if last else 1)
            if not last and msgs:
                msgs = msgs[-1:]  # first contact: answer only the newest message
            if not last and not msgs:
                return
            for m in msgs:
                last = m["id"]
                self._save(ch, last, conv)
                conv = self._answer(ch, m, conv)
                self._save(ch, last, conv)

    def _answer(self, ch, m, conv):
        text = html_to_text(m["body"])
        if not text:
            return conv
        user = self._user_for(m["author_id"][0]) if m.get("author_id") else None
        if not user:
            self.post(ch, "<p>I only answer Odoo users of this company.</p>")
            return conv
        uid = f"odoo-user-{user['id']}"
        cmd = text.strip().lower()
        if cmd in ("/new", "new", "/reset"):
            self.post(ch, "<p>Started a fresh conversation. What would you like to know?</p>")
            return None
        if cmd in ("/help", "help"):
            self.post(ch, f"<p>{HELP}</p>")
            return conv
        if cmd in ("/notes", "/memory"):
            notes = self.analyst.store.active_memory(uid)
            body = "".join(f"<li>{html.escape(n['text'])}</li>" for n in notes) or "<li>Nothing saved yet.</li>"
            self.post(ch, f"<p>What I remember for you:</p><ul>{body}</ul>")
            return conv
        if self.org.get("status", "live") != "live":
            self.post(ch, "<p>I am still being set up for your company. Tenrix will switch me on shortly and post a "
                          "welcome message here.</p>")
            return conv
        fb = Feedback(self, ch)
        try:
            rec = self.analyst.ask(text, user=uid, conv_id=conv, on_progress=lambda t, a: fb.step(self.progress_text(t, a)))
            fb.done.set()
            self.post(ch, md_to_html(rec["answer"]))
            return rec["conversation"]
        except Exception:  # never leave the user without a reply
            traceback.print_exc()
            fb.done.set()
            self.post(ch, "<p>Sorry, something went wrong while answering. Please try again in a moment.</p>")
            return conv
        finally:
            fb.finish()
