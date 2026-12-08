"""Tenrix side of things: which customer organisations exist, their onboarding status, where their files live.

Customer organisations created by onboarding live in data/ (not in git):
  data/orgs/<org>.json          the org config the analyst uses (same shape as orgs/tamfeeds.json)
  data/atlas/<org>.json         the data map of their Odoo
  ~/.tenrix_orgs/<org>.key      "<odoo url> <api key> [database]" (mode 600)
  ~/.tenrix_analyst_secrets.json  {"<org>": {"webhook_token": ...}}
Status: invited -> connected -> setting_up -> review (waiting for Tenrix approval) -> live; failed on errors."""
import datetime
import json
import os
import re
import secrets
import sqlite3
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
KEYS = os.path.expanduser("~/.tenrix_orgs")
SECRETS_FILE = os.path.expanduser("~/.tenrix_analyst_secrets.json")
PUBLIC_URL = os.environ.get("TENRIX_PUBLIC_URL", "https://analyst.172-169-233-189.sslip.io")
_lock = threading.Lock()


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _db():
    os.makedirs(DATA, exist_ok=True)
    db = sqlite3.connect(os.path.join(DATA, "tenrix.db"), check_same_thread=False, timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript("""CREATE TABLE IF NOT EXISTS orgs (
        id TEXT PRIMARY KEY, company TEXT, invite TEXT UNIQUE, status TEXT, created TEXT, updated TEXT,
        odoo_url TEXT, odoo_db TEXT, odoo_version TEXT, contact TEXT, apps TEXT, log TEXT DEFAULT '[]', error TEXT)""")
    return db


DB = _db()


def slug(company):
    s = re.sub(r"[^a-z0-9]+", "-", company.lower()).strip("-")[:24] or "org"
    return f"{s}-{secrets.token_hex(2)}"


def create_invite(company, contact=""):
    oid, code = slug(company), secrets.token_urlsafe(16)
    with _lock:
        DB.execute("INSERT INTO orgs (id, company, invite, status, created, updated, contact) VALUES (?,?,?,?,?,?,?)",
                   (oid, company, code, "invited", now(), now(), contact))
        DB.commit()
    return oid, f"{PUBLIC_URL}/onboard/{code}"


def by_invite(code):
    r = DB.execute("SELECT * FROM orgs WHERE invite = ?", (code,)).fetchone()
    return dict(r) if r else None


def get(oid):
    r = DB.execute("SELECT * FROM orgs WHERE id = ?", (oid,)).fetchone()
    return dict(r) if r else None


def all_orgs():
    return [dict(r) for r in DB.execute("SELECT * FROM orgs ORDER BY created")]


def update(oid, **kw):
    if not kw:
        return
    kw["updated"] = now()
    with _lock:
        DB.execute(f"UPDATE orgs SET {', '.join(k + ' = ?' for k in kw)} WHERE id = ?", (*kw.values(), oid))
        DB.commit()


def log(oid, step, state, detail=""):
    """state: running | done | failed | info. One entry per step; a later entry for the same step replaces it."""
    with _lock:
        r = DB.execute("SELECT log FROM orgs WHERE id = ?", (oid,)).fetchone()
        entries = [e for e in json.loads(r["log"] or "[]") if e["step"] != step]
        entries.append({"step": step, "state": state, "detail": detail, "at": now()})
        DB.execute("UPDATE orgs SET log = ?, updated = ? WHERE id = ?", (json.dumps(entries), now(), oid))
        DB.commit()


def reset_log(oid):
    with _lock:
        DB.execute("UPDATE orgs SET log = '[]', error = NULL WHERE id = ?", (oid,))
        DB.commit()


# ---------- files ----------
def key_path(oid):
    return os.path.join(KEYS, f"{oid}.key")


def save_key(oid, url, key, db=None):
    os.makedirs(KEYS, mode=0o700, exist_ok=True)
    p = key_path(oid)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(" ".join([url, key] + ([db] if db else [])) + "\n")
    return p


def org_path(oid):
    return os.path.join(DATA, "orgs", f"{oid}.json")


def atlas_path(oid):
    return os.path.join(DATA, "atlas", f"{oid}.json")


def save_org_config(oid, cfg):
    os.makedirs(os.path.dirname(org_path(oid)), exist_ok=True)
    tmp = org_path(oid) + ".tmp"
    json.dump(cfg, open(tmp, "w"), indent=1)
    os.replace(tmp, org_path(oid))


def load_secrets():
    try:
        return json.load(open(SECRETS_FILE))
    except FileNotFoundError:
        return {}


def webhook_token(oid):
    """Existing token for the org, or a new one saved to the secrets file."""
    with _lock:
        s = load_secrets()
        if not s.get(oid, {}).get("webhook_token"):
            s.setdefault(oid, {})["webhook_token"] = secrets.token_urlsafe(32)
            fd = os.open(SECRETS_FILE + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(s, f, indent=1)
            os.replace(SECRETS_FILE + ".tmp", SECRETS_FILE)
        return s[oid]["webhook_token"]
