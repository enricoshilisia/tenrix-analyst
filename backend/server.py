"""Tenrix Analyst web service (127.0.0.1:8400 behind Caddy).
POST /odoo/hook/{org_id}?token=...   called by the customer's Odoo automation when a message arrives in an Ask Tenrix chat
GET  /onboard/{invite}               customer onboarding pages (backend/onboarding/web.py)
GET  /health"""
import hmac
import os
import threading

from fastapi import FastAPI, HTTPException, Request

from backend import platform
from backend.cli import analyst as make_analyst
from backend.cli import load_org
from backend.odoo_chat import DiscussBridge
from backend.onboarding.web import router as onboarding

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(onboarding)
_bridges = {}
_guard = threading.Lock()


def _config_stamp(org_id):
    p = f"orgs/{org_id}.json" if os.path.exists(f"orgs/{org_id}.json") else platform.org_path(org_id)
    return os.path.getmtime(p)


def bridge(org_id):
    """One bridge per org; rebuilt when the org's config changes (approval, new users, new data map)."""
    with _guard:
        stamp = _config_stamp(org_id)
        b = _bridges.get(org_id)
        if not b or b[0] != stamp:
            org, box = load_org(org_id)
            b = (stamp, DiscussBridge(org, box.query.o, make_analyst(org_id, org, box), org["odoo_bot_partner_id"]))
            _bridges[org_id] = b
        return b[1]


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/odoo/hook/{org_id}")
async def hook(org_id: str, request: Request, token: str = ""):
    expected = platform.load_secrets().get(org_id, {}).get("webhook_token")
    if not expected or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=404)
    try:
        payload = await request.json()
    except ValueError:
        payload = {}
    if payload.get("_model") == "mail.message" or "res_id" in payload:  # automation on new chat messages
        if payload.get("model") != "discuss.channel":
            return {"ignored": True}
        ch = payload.get("res_id")
    else:  # automation on the channel itself
        ch = payload.get("id") or payload.get("_id")
    if not isinstance(ch, int):
        raise HTTPException(status_code=400, detail="no channel id")
    print(f"hook {org_id}: channel {ch}", flush=True)
    b = bridge(org_id)
    threading.Thread(target=b.handle, args=(ch,), daemon=True).start()  # answer in the background; Odoo gets 200 at once
    return {"accepted": True}
