"""Connects a customer's Odoo and sets up Tenrix Analyst in it, through the API only (works on Odoo Online, Odoo.sh
and on-premise; nothing to install).

The customer creates an internal user "Tenrix Analyst" with an API key. That user IS the bot: it posts the answers,
and the bot can only read what that user may read. During setup it needs admin rights (to add one field, two server
actions and an automation); afterwards the customer removes them and daily use works with normal rights.

Everything here is safe to run again (it finds and updates what it created before)."""
import ipaddress
import json
import socket
import urllib.error
import urllib.parse
import urllib.request

from backend import platform
from backend.connectors.odoo_json2 import OdooError, OdooJson2

# Apps the customer can choose, in their words -> Odoo modules that hold the data
APPS = [
    ("sales", "Sales", ["sale", "sale_management", "sale_stock", "sale_margin"]),
    ("invoicing", "Invoicing and Accounting", ["account", "account_accountant", "account_asset", "account_followup"]),
    ("inventory", "Inventory", ["stock", "stock_account", "stock_landed_costs"]),
    ("purchase", "Purchase", ["purchase", "purchase_stock"]),
    ("manufacturing", "Manufacturing", ["mrp", "mrp_account"]),
    ("pos", "Point of Sale", ["point_of_sale"]),
    ("crm", "CRM", ["crm"]),
    ("projects", "Projects and Timesheets", ["project", "hr_timesheet"]),
    ("expenses", "Expenses", ["hr_expense"]),
    ("employees", "Employees", ["hr"]),
]
SENSITIVE = {"employees"}  # not ticked by default
NEEDED = {"mail": "Discuss", "base_automation": "Automation Rules"}
MONTHS = ["", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


class SetupError(Exception):
    """Message is shown to the customer as is: plain words, what to do."""


# ---------- connection ----------
def check_url(url):
    """https only, and never an address inside our own network."""
    u = urllib.parse.urlparse(url.strip())
    if u.scheme != "https" or not u.hostname:
        raise SetupError("Please enter your Odoo address starting with https:// (for example https://erp.yourcompany.com). "
                         "A secure address is needed because the connection key is sent over it.")
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or 443)
    except socket.gaierror:
        raise SetupError(f"We could not find {u.hostname}. Please check the address.")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise SetupError(f"{u.hostname} points to a private network address, so we cannot reach it from the internet. "
                             "Your Odoo needs a public https address (your IT team can also open it only to Tenrix).")
    return f"https://{u.netloc}"


def odoo_version(url):
    req = urllib.request.Request(url + "/web/webclient/version_info", data=b'{"jsonrpc":"2.0","method":"call","params":{}}',
                                 headers={"Content-Type": "application/json"})
    try:
        res = json.load(urllib.request.urlopen(req, timeout=20)).get("result") or {}
    except (urllib.error.URLError, ValueError, TimeoutError, OSError):
        raise SetupError("We could not reach Odoo at this address. Please check it opens in a browser from outside your "
                         "office network.")
    return res.get("server_version") or "unknown", res.get("server_version_info") or []


def connect(url, key, db=None):
    """Returns (odoo, info). Raises SetupError with a customer-friendly message."""
    url = check_url(url)
    version, vinfo = odoo_version(url)
    major = vinfo[0] if vinfo else None
    if isinstance(major, str):  # 'saas~19'
        major = int("".join(c for c in major if c.isdigit()) or 0)
    if not major or major < 19:
        raise SetupError(f"Your Odoo is version {version}. Tenrix Analyst currently needs Odoo 19 or later. "
                         "Support for Odoo 17 and 18 is coming; we will contact you.")
    o = OdooJson2(url, key.strip(), timeout=60, db=(db or "").strip() or None)
    try:
        ctx = o.call("res.users", "context_get")
    except OdooError as e:
        m = str(e).lower()
        if "database" in m:
            raise SetupError("This Odoo server has several databases. Please enter the database name too.")
        raise SetupError("Odoo did not accept the key. Please create a new key for the Tenrix Analyst user and paste it "
                         "again (copy the whole key).")
    except (urllib.error.URLError, OSError):
        raise SetupError("We could not reach Odoo at this address. Please try again in a minute.")
    uid = ctx.get("uid")
    me = o.search_read("res.users", [["id", "=", uid]], ["name", "login", "partner_id", "share"])[0]
    if me["share"]:
        raise SetupError("The key belongs to a portal user. Please use an internal user called Tenrix Analyst.")
    admin = o.call("res.users", "has_group", ids=[uid], group_ext_id="base.group_system")
    comp = o.search_read("res.company", [], ["name", "currency_id"], limit=1)[0]
    return o, {"url": url, "db": o.db, "version": version, "uid": uid, "user": me["name"], "login": me["login"],
               "partner_id": me["partner_id"][0], "admin": bool(admin), "company": comp["name"],
               "currency": comp["currency_id"][1]}


def installed_modules(o):
    return {m["name"] for m in o.search_read("ir.module.module", [["state", "=", "installed"]], ["name"])}


def available_apps(o):
    inst = installed_modules(o)
    return [{"code": c, "label": lab, "modules": [m for m in mods if m in inst], "default": c not in SENSITIVE}
            for c, lab, mods in APPS if mods[0] in inst]


def internal_users(o, exclude_uid):
    us = o.search_read("res.users", [["share", "=", False], ["active", "=", True], ["id", "!=", exclude_uid]],
                       ["id", "name", "login"], order="name")
    return [u for u in us if u["id"] > 2 or u["login"] not in ("__system__", "public")]


def fiscal_year(o):
    try:
        c = o.search_read("res.company", [], ["fiscalyear_last_month", "fiscalyear_last_day"], limit=1)[0]
        m, d = int(c["fiscalyear_last_month"]), int(c["fiscalyear_last_day"])
    except (OdooError, KeyError, ValueError, TypeError, IndexError):
        return "January to December"
    start = m % 12 + 1
    return f"1 {MONTHS[start]} to {d} {MONTHS[m]}"


# ---------- setup in Odoo ----------
UI_CODE = '''# Tenrix Analyst: typing indicator and status line in Ask Tenrix channels. Acts only on its own messages.
bot = %d
op = env.context.get("tenrix_op")
ch = record.sudo()
if ch.x_tenrix:
    if op == "typing":
        mem = env["discuss.channel.member"].sudo().search([("channel_id", "=", ch.id), ("partner_id", "=", bot)], limit=1)
        if mem:
            mem._notify_typing(bool(env.context.get("tenrix_on", True)))
    elif op == "update":
        msg = env["mail.message"].sudo().browse(int(env.context.get("tenrix_msg") or 0))
        if msg.exists() and msg.model == "discuss.channel" and msg.res_id == ch.id and msg.author_id.id == bot:
            if env.context.get("tenrix_delete"):
                ch._message_update_content(msg, body="", attachment_ids=[])
            else:
                ch._message_update_content(msg, body=env.context.get("tenrix_body") or "")
'''
CHANNEL_DESC = "Your AI business analyst. Ask in plain words. /new = fresh conversation, /notes = what it remembers, /help."


class OdooSetup:
    def __init__(self, o: OdooJson2, info: dict, oid: str):
        self.o, self.info, self.oid = o, info, oid
        self.bot = info["partner_id"]

    def _one(self, model, domain):
        r = self.o.call(model, "search", domain=domain, limit=1)
        return r[0] if r else None

    def _model_id(self, model):
        return self._one("ir.model", [["model", "=", model]])

    def check_ready(self):
        if not self.info["admin"]:
            raise SetupError("The Tenrix Analyst user needs admin rights during setup (Settings > Users > Tenrix Analyst > "
                             "Administration: Settings). You can remove them again when setup is finished.")
        missing = [label for mod, label in NEEDED.items() if mod not in installed_modules(self.o)]
        if missing:
            raise SetupError("Please install these Odoo apps first: " + ", ".join(missing) +
                             ". (Automation Rules is under Apps; remove the 'Apps' filter and search for it.)")

    def field(self):
        if not self._one("ir.model.fields", [["model", "=", "discuss.channel"], ["name", "=", "x_tenrix"]]):
            self.o.call("ir.model.fields", "create", vals_list=[{
                "model_id": self._model_id("discuss.channel"), "name": "x_tenrix", "ttype": "boolean",
                "field_description": "Tenrix Analyst channel"}])

    def ui_action(self):
        mid = self._model_id("discuss.channel")
        vals = {"name": "Tenrix Analyst: chat UI", "model_id": mid, "state": "code", "code": UI_CODE % self.bot}
        aid = self._one("ir.actions.server", [["name", "=", vals["name"]], ["model_id", "=", mid]])
        if aid:
            self.o.call("ir.actions.server", "write", ids=[aid], vals=vals)
        else:
            aid = self.o.call("ir.actions.server", "create", vals_list=[vals])[0]
        return aid

    def channels(self, user_ids):
        """One private 'Ask Tenrix' chat per chosen user, with only that user and the bot in it."""
        users = self.o.search_read("res.users", [["id", "in", user_ids]], ["id", "name", "partner_id"])
        out = []
        for u in users:
            pid = u["partner_id"][0]
            ch = self.o.search_read("discuss.channel", [["x_tenrix", "=", True], ["channel_member_ids.partner_id", "=", pid],
                                                        ["channel_member_ids.partner_id", "=", self.bot]], ["id"], limit=1)
            if ch:
                cid = ch[0]["id"]
            else:
                cid = self.o.call("discuss.channel", "create", vals_list=[{
                    "name": "Ask Tenrix", "channel_type": "group", "x_tenrix": True, "description": CHANNEL_DESC,
                    "channel_member_ids": [[0, 0, {"partner_id": pid}], [0, 0, {"partner_id": self.bot}]]}])[0]
            out.append({"channel": cid, "user_id": u["id"], "name": u["name"]})
        return out

    def trigger(self, channel_ids):
        """Automation: a new message in one of the Ask Tenrix chats -> tell the Tenrix server (message id only)."""
        mm = self._model_id("mail.message")
        fields = self.o.call("ir.model.fields", "search", domain=[["model", "=", "mail.message"], ["name", "in", ["id", "model", "res_id"]]])
        name = "Tenrix Analyst: new chat message"
        hook = {"name": name, "model_id": mm, "state": "webhook",
                "webhook_url": f"{platform.PUBLIC_URL}/odoo/hook/{self.oid}?token={platform.webhook_token(self.oid)}",
                "webhook_field_ids": [[6, 0, fields]]}
        wid = self._one("ir.actions.server", [["name", "=", name], ["model_id", "=", mm]])
        if wid:
            self.o.call("ir.actions.server", "write", ids=[wid], vals=hook)
        else:
            wid = self.o.call("ir.actions.server", "create", vals_list=[hook])[0]
        dom = (f"[('model', '=', 'discuss.channel'), ('res_id', 'in', {sorted(channel_ids)}), "
               f"('message_type', '=', 'comment'), ('author_id', '!=', {self.bot})]")
        auto = {"name": name, "model_id": mm, "trigger": "on_create", "filter_domain": dom, "action_server_ids": [[6, 0, [wid]]]}
        aid = self._one("base.automation", [["name", "=", name]])
        if aid:
            self.o.call("base.automation", "write", ids=[aid], vals=auto)
        else:
            self.o.call("base.automation", "create", vals_list=[auto])
        return wid

    def test_ui(self, action_id, channel_id):
        """Typing indicator on and off, as the daily (non-admin) connection will do it."""
        for on in (True, False):
            self.o.call("ir.actions.server", "run", ids=[action_id], context={
                "active_model": "discuss.channel", "active_id": channel_id, "active_ids": [channel_id],
                "tenrix_op": "typing", "tenrix_on": on})


def daily_check(o, org):
    """After the customer removed admin rights: can the bot still read its chats and show typing? Returns problems."""
    problems = []
    chans = org.get("channels") or []
    try:
        if chans:
            o.search_read("mail.message", [["model", "=", "discuss.channel"], ["res_id", "=", chans[0]["channel"]]], ["id"], limit=1)
            o.call("ir.actions.server", "run", ids=[org["odoo_chat_ui_action_id"]], context={
                "active_model": "discuss.channel", "active_id": chans[0]["channel"], "active_ids": [chans[0]["channel"]],
                "tenrix_op": "typing", "tenrix_on": False})
    except OdooError as e:
        problems.append(f"chat: {e}")
    return problems
