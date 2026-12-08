"""Customer onboarding pages: /onboard/<invite code>. Server-rendered HTML, no login: the invite link is the secret
(long random code, one per customer, it stops accepting changes once the customer is live)."""
import html
import json
import urllib.parse

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from backend import platform
from backend.onboarding import flow
from backend.onboarding.odoo_setup import SetupError, available_apps, connect, daily_check, internal_users

router = APIRouter()
e = html.escape

CSS = """
*{box-sizing:border-box}body{margin:0;font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;background:#f4f6f8;
color:#1f2933;line-height:1.5}.wrap{max-width:760px;margin:0 auto;padding:32px 20px 60px}
.brand{font-weight:700;font-size:15px;letter-spacing:.3px;color:#0b5cad;margin-bottom:18px}
.card{background:#fff;border:1px solid #e1e6eb;border-radius:10px;padding:26px 28px;margin-bottom:18px}
h1{font-size:22px;margin:0 0 6px}h2{font-size:17px;margin:0 0 12px}p{margin:8px 0}.muted{color:#5f6b7a;font-size:14px}
ol{padding-left:20px;margin:8px 0}li{margin:6px 0}label{display:block;font-weight:600;font-size:14px;margin:14px 0 4px}
input[type=text],input[type=password],input[type=url]{width:100%;padding:10px 12px;border:1px solid #c9d1d9;border-radius:7px;font-size:15px}
.btn{display:inline-block;background:#0b5cad;color:#fff;border:0;border-radius:7px;padding:11px 20px;font-size:15px;
font-weight:600;cursor:pointer;margin-top:18px;text-decoration:none}.btn.light{background:#e8eef5;color:#0b5cad}
.err{background:#fdecec;border:1px solid #f5c2c2;color:#8a1c1c;padding:11px 14px;border-radius:7px;margin:12px 0}
.ok{background:#eaf6ee;border:1px solid #bfe3c9;color:#1d5e33;padding:11px 14px;border-radius:7px;margin:12px 0}
.check{display:flex;gap:10px;align-items:flex-start;padding:7px 0;font-weight:400}.check input{margin-top:4px}
.steps{list-style:none;padding:0}.steps li{display:flex;gap:12px;padding:10px 0;border-bottom:1px solid #eef1f4}
.dot{width:22px;height:22px;border-radius:50%;flex:none;display:flex;align-items:center;justify-content:center;font-size:13px;
color:#fff;background:#c9d1d9}.done .dot{background:#2e9d57}.running .dot{background:#0b5cad}.failed .dot{background:#c0392b}
code{background:#eef1f4;padding:1px 6px;border-radius:4px;font-size:13px}.cols{columns:2;column-gap:24px}
@media(max-width:560px){.cols{columns:1}}"""


def page(title, body, refresh=None):
    meta = f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    return HTMLResponse(f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">{meta}<title>{e(title)} · Tenrix Analyst</title>
<meta name="robots" content="noindex"><style>{CSS}</style></head><body><div class="wrap">
<div class="brand">TENRIX ANALYST</div>{body}</div></body></html>""")


def not_found():
    return page("Link not valid", '<div class="card"><h1>This link is not valid</h1><p>Please use the setup link Tenrix '
                                  'sent you, or contact Tenrix for a new one.</p></div>')


async def form(request):
    return urllib.parse.parse_qs((await request.body()).decode(), keep_blank_values=True)


def _odoo(org):
    url, key, *db = open(platform.key_path(org["id"])).read().split()
    return connect(url, key, db[0] if db else None)


# ---------- step 1: connect ----------
GUIDE = """
<div class="card"><h2>Before you start (about 10 minutes, in your Odoo)</h2>
<p class="muted">Tenrix Analyst works through its own Odoo user, so you stay in control of what it can see. This user
needs one Odoo user licence.</p>
<ol>
<li><b>Create the user.</b> In Odoo go to <i>Settings &rsaquo; Users &amp; Companies &rsaquo; Users &rsaquo; New</i>.
 Name: <code>Tenrix Analyst</code>. Email: any address you control, for example <code>tenrix@yourcompany.com</code>.
 Make it an <b>Internal User</b>, and under <i>Preferences</i> set <i>Notification</i> to <b>Handle in Odoo</b>
 (otherwise it gets an email for every chat message).</li>
<li><b>Give it access.</b> Choose <b>User</b> level for each app it should read (Sales, Inventory, Accounting and so on).
 For the setup only, also set <i>Administration</i> to <b>Settings</b>. You will remove this at the end.</li>
<li><b>Set a password.</b> Save, then use <i>Actions &rsaquo; Change Password</i> on that user.</li>
<li><b>Create the key.</b> Log in as Tenrix Analyst (a private browser window is easiest), click the avatar
 (top right) &rsaquo; <i>My Preferences</i> &rsaquo; <i>Account Security</i> &rsaquo; <i>New API Key</i>. Name it
 <code>Tenrix</code>, choose the <b>longest duration</b> offered, and copy the key.</li>
<li><b>Paste it below.</b> The key is shown only once in Odoo. Do not send it by email or chat.</li>
</ol>
<p class="muted">Also make sure the apps <b>Discuss</b> and <b>Automation Rules</b> are installed. Tenrix Analyst
needs Odoo 19 or later, reachable on a secure (https) address.</p></div>"""


def connect_page(org, error=None, url="", db=""):
    err = f'<div class="err">{e(error)}</div>' if error else ""
    return page("Connect your Odoo", f"""
<div class="card"><h1>Welcome{', ' + e(org['company']) if org.get('company') else ''}</h1>
<p>This page connects your Odoo to Tenrix Analyst, your AI business analyst. Your staff will ask questions in plain
words inside Odoo, and get answers from your own data.</p></div>{GUIDE}
<div class="card"><h2>Connect</h2>{err}
<form method="post" action="/onboard/{e(org['invite'])}/connect" autocomplete="off">
<label>Odoo address</label><input type="url" name="url" required placeholder="https://erp.yourcompany.com" value="{e(url)}">
<label>Database name <span class="muted">(only if your Odoo server has several databases)</span></label>
<input type="text" name="db" value="{e(db)}">
<label>API key of the Tenrix Analyst user</label><input type="password" name="key" required>
<button class="btn" type="submit">Connect</button>
<p class="muted">The key is kept on the Tenrix server, readable only by the Tenrix Analyst service, and used only to
read your data and post answers in the Ask Tenrix chats. You can switch it off at any time by deleting the key in Odoo.</p>
</form></div>""")


@router.get("/onboard/{code}")
def onboard(code: str):
    org = platform.by_invite(code)
    if not org:
        return not_found()
    st = org["status"]
    if st == "invited":
        return connect_page(org)
    if st == "connected":
        return choose_page(org)
    if st == "live":
        return live_page(org)
    return status_page(org)


@router.post("/onboard/{code}/connect")
async def do_connect(code: str, request: Request):
    org = platform.by_invite(code)
    if not org or org["status"] not in ("invited", "connected", "failed"):
        return not_found()
    f = await form(request)
    url, db, key = (f.get("url") or [""])[0].strip(), (f.get("db") or [""])[0].strip(), (f.get("key") or [""])[0].strip()
    try:
        _, info = connect(url, key, db or None)
    except SetupError as ex:
        return connect_page(org, str(ex), url, db)
    platform.save_key(org["id"], info["url"], key, info["db"])
    platform.update(org["id"], status="connected", company=info["company"], odoo_url=info["url"], odoo_db=info["db"],
                    odoo_version=info["version"], error=None)
    return RedirectResponse(f"/onboard/{code}", status_code=303)


# ---------- step 2: choose areas and people ----------
def choose_page(org, error=None):
    try:
        o, info = _odoo(org)
        apps, users = available_apps(o), internal_users(o, info["uid"])
    except SetupError as ex:
        platform.update(org["id"], status="invited")
        return connect_page(org, str(ex))
    prev = json.loads(org["apps"] or "{}")
    err = f'<div class="err">{e(error)}</div>' if error else ""
    admin = "" if info["admin"] else ('<div class="err">The Tenrix Analyst user does not have admin rights yet. Please set '
                                      '<i>Administration: Settings</i> on it for the setup, then continue.</div>')
    app_html = "".join(
        f'<label class="check"><input type="checkbox" name="apps" value="{a["code"]}" '
        f'{"checked" if (a["code"] in prev.get("apps", []) if prev else a["default"]) else ""}><span>{e(a["label"])}'
        f'{" <span class=muted>(salaries and personal details: tick only if needed)</span>" if not a["default"] else ""}</span></label>'
        for a in apps)
    user_html = "".join(
        f'<label class="check"><input type="checkbox" name="users" value="{u["id"]}" '
        f'{"checked" if u["id"] in prev.get("users", []) else ""}><span>{e(u["name"])} <span class="muted">{e(u["login"])}</span></span></label>'
        for u in users)
    return page("Choose", f"""
<div class="card"><h1>Connected to {e(info['company'])}</h1><p class="muted">Odoo {e(info['version'])} · signed in as
{e(info['user'])}</p>{admin}{err}</div>
<form method="post" action="/onboard/{e(org['invite'])}/setup">
<div class="card"><h2>1. What may Tenrix Analyst read?</h2>
<p class="muted">Only the areas you tick. It can only read, never change anything, and it never sees more than the
Tenrix Analyst user may see in Odoo.</p>{app_html or '<p>No supported apps found.</p>'}</div>
<div class="card"><h2>2. Who will use it?</h2>
<p class="muted">Each person gets their own private <b>Ask Tenrix</b> chat in Odoo Discuss. You can add people later.</p>
<div class="cols">{user_html}</div></div>
<button class="btn" type="submit">Set up Tenrix Analyst</button>
<a class="btn light" href="#" onclick="document.getElementById('re').submit();return false">Use a different Odoo or key</a>
</form><form id="re" method="post" action="/onboard/{e(org['invite'])}/reset"></form>""")


@router.post("/onboard/{code}/setup")
async def do_setup(code: str, request: Request):
    org = platform.by_invite(code)
    if not org or org["status"] not in ("connected", "failed"):
        return not_found()
    f = await form(request)
    apps = f.get("apps", [])
    users = [int(u) for u in f.get("users", []) if u.isdigit()]
    if not apps or not users:
        return choose_page(org, "Please tick at least one area and one person.")
    flow.start(org["id"], apps, users)
    return RedirectResponse(f"/onboard/{code}", status_code=303)


@router.post("/onboard/{code}/reset")
def do_reset(code: str):
    org = platform.by_invite(code)
    if org and org["status"] in ("connected", "failed"):
        platform.update(org["id"], status="invited")
    return RedirectResponse(f"/onboard/{code}", status_code=303)


@router.post("/onboard/{code}/retry")
def do_retry(code: str):
    org = platform.by_invite(code)
    if org and org["status"] == "failed":
        platform.update(org["id"], status="connected")
    return RedirectResponse(f"/onboard/{code}", status_code=303)


# ---------- step 3: progress, review, live ----------
def steps_html(org):
    log = {x["step"]: x for x in json.loads(org["log"] or "[]")}
    out = []
    for key, label in flow.STEPS:
        x = log.get(key, {})
        stt = x.get("state", "")
        icon = {"done": "&#10003;", "failed": "!", "running": "&hellip;"}.get(stt, "")
        out.append(f'<li class="{stt}"><span class="dot">{icon}</span><div><b>{e(label)}</b>'
                   f'<div class="muted">{e(x.get("detail", ""))}</div></div></li>')
    return '<ul class="steps">' + "".join(out) + "</ul>"


def status_page(org, note=None):
    st = org["status"]
    extra = ""
    if st == "failed":
        extra = (f'<form method="post" action="/onboard/{e(org["invite"])}/retry"><button class="btn">Try again</button></form>')
    if st == "review":
        extra = admin_card(org, note)
    title = {"setting_up": "Setting up", "review": "Almost ready", "failed": "Setup stopped"}.get(st, "Setup")
    return page(title, f"""<div class="card"><h1>{e(title)}</h1>
<p class="muted">{e(org.get('company') or '')}</p>{steps_html(org)}</div>{extra}""", refresh=4 if st == "setting_up" else None)


def admin_card(org, note=None):
    return f"""<div class="card"><h2>One last thing: remove the admin rights</h2>
<p>Setup is done in your Odoo. Please go to <i>Settings &rsaquo; Users &rsaquo; Tenrix Analyst</i> and set
<i>Administration</i> back to empty, then click the button below. Daily use needs normal rights only.</p>{note or ''}
<form method="post" action="/onboard/{e(org['invite'])}/check"><button class="btn">I removed them, check</button></form>
<p class="muted">Tenrix then checks answers on your data and switches it on. You will see a welcome message in your
Ask Tenrix chats.</p></div>"""


@router.post("/onboard/{code}/check")
def do_check(code: str):
    org = platform.by_invite(code)
    if not org or org["status"] not in ("review", "live"):
        return not_found()
    try:
        o, info = _odoo(org)
        cfg = json.load(open(platform.org_path(org["id"])))
        problems = daily_check(o, cfg)
    except SetupError as ex:
        info, problems = {"admin": False}, [str(ex)]
    if info.get("admin"):
        note = '<div class="err">The Tenrix Analyst user still has admin rights. Please remove them and check again.</div>'
    elif problems:
        note = ('<div class="err">Without admin rights the Tenrix Analyst user cannot open its chats. Please make sure '
                'it is an Internal User with access to Discuss, then check again.</div>')
    else:
        platform.log(org["id"], "rights", "done", "Admin rights removed")
        note = '<div class="ok">All good: Tenrix Analyst works with normal rights.</div>'
    org = platform.by_invite(code)
    return live_page(org, note) if org["status"] == "live" else status_page(org, note)


def live_page(org, note=None):
    return page("Ready", f"""<div class="card"><h1>Tenrix Analyst is on</h1>{note or ''}
<p>Open <b>Discuss</b> in Odoo and click the <b>Ask Tenrix</b> chat. Ask in plain words, for example
<i>How much did we sell last month?</i></p>
<ul><li><b>/new</b> starts a fresh conversation</li><li><b>/notes</b> shows what it remembers about your preferences</li>
<li><b>/help</b> shows examples</li></ul></div>""")
