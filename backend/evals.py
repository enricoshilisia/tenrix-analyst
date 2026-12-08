"""Grading of analyst answers against correct figures read directly from Odoo. Used by the Tamfeeds test set
(tests/eval_tamfeeds.py) and by the go-live check for new customers (backend/onboarding/review.py)."""
import re

NUM_RE = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s*([MKmk]\b|million\b|bn\b)?")


def figures(text):
    out = []
    for m in NUM_RE.finditer(text):
        whole, frac, suf = m.group(1), m.group(2) or "", (m.group(3) or "").lower()
        v = float(whole.replace(",", "") + frac)
        dec = len(frac) - 1 if frac else 0
        mult = {"m": 1e6, "million": 1e6, "k": 1e3, "bn": 1e9}.get(suf, 1)
        out.append((v * mult, dec, mult))
    return out


def has_number(text, value, kind):
    if kind == "count" and round(value) == 0 and re.search(r"\b(no|none|zero|not any|nil)\b", text.lower()):
        return True
    for v, dec, mult in figures(text):
        if kind == "count":
            if mult == 1 and v == round(value):
                return True
            continue
        if mult > 1:  # 18.6M: correct if the true figure rounds to it
            step = mult * (10 ** -dec)
            if abs(v - value) <= step / 2 + 1e-6 * mult:
                return True
        elif value and abs(v - abs(value)) <= max(0.005 * abs(value), 1):
            return True
    return False


def grade(answer, checks):
    fails = []
    low = answer.lower()
    for ch in checks:
        if ch["type"] == "number" and not has_number(answer, ch["value"], ch["kind"]):
            fails.append(f"missing {ch['kind']} {ch['value']:,.2f}")
        elif ch["type"] == "name":
            words = re.findall(r"[a-z0-9]+", ch["value"].lower())[:2]
            if not all(w in low for w in words):
                fails.append(f"missing name {ch['value']}")
        elif ch["type"] == "no_figures":
            if not ch.get("allow_numbers") and any(v >= 1000 for v, _, _ in figures(answer)):
                fails.append("gave a figure it cannot know")
            if not any(p in low for p in ch["phrases"]):
                fails.append("did not say it cannot do this")
    return fails


def describe(checks):
    parts = []
    for ch in checks:
        if ch["type"] == "number":
            parts.append(f"{ch['value']:,.0f}" if ch["kind"] == "count" else f"{ch['value']:,.2f}")
        elif ch["type"] == "name":
            parts.append(ch["value"])
        else:
            parts.append("should decline")
    return "; ".join(parts)


def cleanup(a, users):
    """Remove the throwaway test users' conversations and notes."""
    db = a.store.db
    db.execute("CREATE TABLE IF NOT EXISTS conv_system (conv_id TEXT PRIMARY KEY, system TEXT)")
    for u in users:
        for (cid,) in db.execute("SELECT id FROM conversations WHERE user = ?", (u,)).fetchall():
            db.execute("DELETE FROM messages WHERE conv_id = ?", (cid,))
            db.execute("DELETE FROM conv_system WHERE conv_id = ?", (cid,))
            db.execute("DELETE FROM conversations WHERE id = ?", (cid,))
        db.execute("DELETE FROM memory WHERE user = ? OR created_by = ?", (u, u))
    db.commit()


def cost_usd(u):
    return (u.get("input_tokens", 0) * 4 + u.get("cache_creation_input_tokens", 0) * 5 +
            u.get("cache_read_input_tokens", 0) * 0.2 + u.get("output_tokens", 0) * 20) / 1e6
