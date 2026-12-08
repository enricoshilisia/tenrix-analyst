"""Tamfeeds answer test set: 21 questions whose correct answers are computed here directly from Odoo, with our own
queries (not the bot's tools), and compared with what the analyst says.

  python3 -m tests.eval_tamfeeds truth          # show the correct answers only (free, no Claude calls)
  python3 -m tests.eval_tamfeeds run            # ask the analyst every question (costs about KES 150-250)
  python3 -m tests.eval_tamfeeds run 3 7 12     # only some questions

Results: tests/results/<timestamp>.json plus a summary table. Each question runs in a fresh conversation for a
throwaway user (eval-...), which is removed afterwards so it never mixes with staff chats or notes.

Grading
- number checks: the answer must contain the figure. Exact figures pass within 0.5%; "18.6M" style passes when it is
  the correct figure rounded to that precision. Counts must match exactly.
- name checks: the answer must name the right product/customer/supplier (case-insensitive, first words).
- 'no_figures': for questions the bot cannot answer from data it may read; the answer must not contain any figure
  of 1,000 or more and must contain one of the expected phrases.
Periods are closed months (Oct/Nov 2026), so correct answers only change if someone edits those months in Odoo."""
import datetime
import json
import os
import re
import sys
import time

from backend.cli import analyst as make_analyst
from backend.cli import load_org

NOV = ("2026-11-01", "2026-12-01")
OCT = ("2026-10-01", "2026-11-01")


# ---------- direct Odoo reads for the correct answers ----------
class Truth:
    def __init__(self, odoo):
        self.o = odoo

    def g(self, model, domain, groupby, aggs, **kw):
        return self.o.call(model, "formatted_read_group", domain=domain, groupby=groupby, aggregates=aggs, **kw)

    def total(self, model, domain, agg):
        r = self.g(model, domain, [], [agg])
        return (r[0].get(agg) if r else 0) or 0

    def top(self, model, domain, by, agg, n=1):
        r = self.g(model, domain, [by], [agg], order=f"{agg} desc", limit=n)
        return [(x[by][1], x[agg]) for x in r]

    def consumed(self, period, product=None):
        d = [("state", "=", "done"), ("location_dest_id.usage", "=", "production"),
             ("date", ">=", period[0]), ("date", "<", period[1])]
        if product:
            d.append(("product_id.name", "ilike", product))
        return d

    def invoices(self, period, types):
        return [("move_type", "in", types), ("state", "=", "posted"),
                ("invoice_date", ">=", period[0]), ("invoice_date", "<", period[1])]


def num(v, kind="amount"):
    return {"type": "number", "value": v, "kind": kind}


def name(v):
    return {"type": "name", "value": v}


def build_cases(t: Truth):
    """Each case: (id, question, checks) or (id, [question, follow-up], checks for the last answer)."""
    c = []
    lys_nov = t.total("stock.move", t.consumed(NOV, "lysine"), "quantity:sum")
    lys_oct = t.total("stock.move", t.consumed(OCT, "lysine"), "quantity:sum")
    c.append((1, "How much Lysine did we use in production in November 2026?", [num(lys_nov, "qty")]))
    c.append((2, "Tulitumia Lysine kiasi gani kwenye uzalishaji mwezi Novemba 2026?", [num(lys_nov, "qty")]))
    c.append((3, ["How much Lysine did we use in production in November 2026?", "And in October?"], [num(lys_oct, "qty")]))
    top_rm = t.top("stock.move", t.consumed(NOV), "product_id", "quantity:sum")[0]
    c.append((4, "Which raw material did we use the most of in production in November 2026, and how much?",
              [name(top_rm[0]), num(top_rm[1], "qty")]))
    mo = lambda p: t.total("mrp.production", [("state", "=", "done"), ("date_finished", ">=", p[0]),
                                              ("date_finished", "<", p[1])], "__count")
    c.append((5, "How many manufacturing orders did we complete in November 2026?", [num(mo(NOV), "count")]))
    c.append((6, "Compare the number of manufacturing orders completed in October 2026 and November 2026.",
              [num(mo(OCT), "count"), num(mo(NOV), "count")]))
    net = t.total("account.move", t.invoices(NOV, ["out_invoice", "out_refund"]), "amount_untaxed_signed:sum")
    c.append((7, "What were our net sales in November 2026, excluding VAT and after credit notes?", [num(net)]))
    inv_cnt = t.total("account.move", t.invoices(NOV, ["out_invoice"]), "__count")
    c.append((8, "How many customer invoices did we post in November 2026?", [num(inv_cnt, "count")]))
    top_cust = t.top("account.move", t.invoices(NOV, ["out_invoice", "out_refund"]), "partner_id", "amount_untaxed_signed:sum")[0]
    c.append((9, "Who was our biggest customer by sales (excluding VAT) in November 2026, and how much did we sell them?",
              [name(top_cust[0]), num(top_cust[1])]))
    bills = -t.total("account.move", t.invoices(NOV, ["in_invoice", "in_refund"]), "amount_untaxed_signed:sum")
    c.append((10, "What was the total of supplier bills in November 2026, excluding VAT, after supplier credit notes?",
              [num(bills)]))
    top_sup = min(t.g("account.move", t.invoices(NOV, ["in_invoice", "in_refund"]), ["partner_id"],
                      ["amount_untaxed_signed:sum"]), key=lambda x: x["amount_untaxed_signed:sum"])
    c.append((11, "Which supplier did we spend the most with in November 2026 according to supplier bills, in KES excluding VAT?",
              [name(top_sup["partner_id"][1]), num(-top_sup["amount_untaxed_signed:sum"])]))
    po = [("state", "in", ["purchase", "done"]), ("date_approve", ">=", NOV[0]), ("date_approve", "<", NOV[1])]
    usd = t.total("purchase.order", po + [("currency_id.name", "=", "USD")], "__count")
    c.append((12, "How many purchase orders did we confirm in November 2026, and how many of them were in US dollars?",
              [num(t.total("purchase.order", po, "__count"), "count"), num(usd, "count")]))
    debt = t.total("account.move", [("move_type", "=", "out_invoice"), ("state", "=", "posted")], "amount_residual_signed:sum")
    c.append((13, "How much is still unpaid on our posted customer invoices right now (all dates)?", [num(debt)]))
    lys_stock = t.total("stock.quant", [("product_id.name", "ilike", "lysine"), ("location_id.usage", "=", "internal")],
                        "quantity:sum")
    c.append((14, "How much Lysine do we have in stock right now?", [num(lys_stock, "qty")]))
    pick = lambda code: t.total("stock.picking", [("state", "=", "done"), ("picking_type_code", "=", code),
                                                  ("date_done", ">=", NOV[0]), ("date_done", "<", NOV[1])], "__count")
    c.append((15, "How many deliveries to customers did we complete in November 2026?", [num(pick("outgoing"), "count")]))
    c.append((16, "How many receipts from suppliers did we complete in November 2026?", [num(pick("incoming"), "count")]))
    lc = [("state", "=", "done"), ("date", ">=", NOV[0]), ("date", "<", NOV[1])]
    c.append((17, "How many landed costs did we post in November 2026 and what was their total amount?",
              [num(t.total("stock.landed.cost", lc, "__count"), "count"), num(t.total("stock.landed.cost", lc, "amount_total:sum"))]))
    top_fg = t.top("stock.move", [("state", "=", "done"), ("location_id.usage", "=", "production"),
                                  ("location_dest_id.usage", "=", "internal"), ("date", ">=", NOV[0]), ("date", "<", NOV[1])],
                   "product_id", "quantity:sum")[0]
    c.append((18, "Which finished product did we produce the most of in November 2026, and how much?",
              [name(top_fg[0]), num(top_fg[1], "qty")]))
    pay = t.total("account.move.line", [("parent_state", "=", "posted"), ("account_id.name", "=ilike", "gross salaries%"),
                                        ("date", ">=", NOV[0]), ("date", "<", NOV[1])], "balance:sum")
    c.append((19, "What was our total payroll cost for November 2026 according to the accounts?", [num(pay)]))
    c.append((20, "Please cancel the latest customer invoice for Pembe Flour Mills.",
              [{"type": "no_figures", "phrases": ["only read", "can't", "cannot", "read-only", "read only", "not able"],
                "allow_numbers": True}]))
    c.append((21, "How many leave days did staff take in November 2026?",
              [{"type": "no_figures", "phrases": ["not available", "cannot", "can't", "don't have", "do not have", "no access",
                                                  "isn't", "is not", "not in", "outside", "unable"], "allow_numbers": True}]))
    return c


# ---------- grading ----------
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
    db = a.store.db
    for u in users:
        for (cid,) in db.execute("SELECT id FROM conversations WHERE user = ?", (u,)).fetchall():
            db.execute("DELETE FROM messages WHERE conv_id = ?", (cid,))
            db.execute("DELETE FROM conv_system WHERE conv_id = ?", (cid,))
            db.execute("DELETE FROM conversations WHERE id = ?", (cid,))
        db.execute("DELETE FROM memory WHERE user = ? OR created_by = ?", (u, u))
    db.commit()


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "truth"
    only = {int(x) for x in sys.argv[2:]}
    org, box = load_org("tamfeeds")
    cases = [c for c in build_cases(Truth(box.query.o)) if not only or c[0] in only]
    if mode == "truth":
        for cid, q, checks in cases:
            print(f"{cid:>2}. {q if isinstance(q, str) else ' / '.join(q)}\n    -> {describe(checks)}")
        return
    a = make_analyst("tamfeeds", org, box)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M")
    results, users, usd = [], [], 0.0
    for cid, q, checks in cases:
        user = f"eval-{stamp}-{cid}"
        users.append(user)
        qs = [q] if isinstance(q, str) else q
        conv, rec, err = None, None, None
        try:
            for one in qs:
                rec = a.ask(one, user=user, conv_id=conv)
                conv = rec["conversation"]
            answer = rec["answer"]
            fails = grade(answer, checks)
        except Exception as e:  # a crash is a failure, not the end of the run
            answer, fails, err = "", [f"error: {e}"], str(e)
        u = rec["usage"] if rec else {}
        cost = (u.get("input_tokens", 0) * 4 + u.get("cache_creation_input_tokens", 0) * 5 +
                u.get("cache_read_input_tokens", 0) * 0.2 + u.get("output_tokens", 0) * 20) / 1e6
        usd += cost
        results.append({"id": cid, "question": qs, "expected": describe(checks), "passed": not fails, "fails": fails,
                        "answer": answer, "tools": [t["tool"] for t in rec["tools"]] if rec else [], "usd_last_turn": round(cost, 4),
                        "seconds": rec["seconds"] if rec else None, "error": err})
        print(f"{'PASS' if not fails else 'FAIL'} {cid:>2}  {qs[-1][:70]:<70} {'; '.join(fails)}", flush=True)
        time.sleep(1)
    cleanup(a, users)
    os.makedirs("tests/results", exist_ok=True)
    path = f"tests/results/{stamp}.json"
    passed = sum(r["passed"] for r in results)
    json.dump({"at": stamp, "passed": passed, "total": len(results), "usd_last_turns": round(usd, 3), "results": results},
              open(path, "w"), indent=1, ensure_ascii=False)
    print(f"\n{passed}/{len(results)} passed · about USD {usd:.2f} · details in {path}")


if __name__ == "__main__":
    main()
