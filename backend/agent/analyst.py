"""The analyst agent: conversations with history and memory. Manual tool loop (we need audit, limits and approvals).
Numbers come from tools; Claude chooses the tools and explains the result.

History rules (Claude Opus 5.5): a conversation is append-only. The system prompt is frozen when the conversation
starts, in two parts: the shared instructions and company facts (same for everyone, cached once per company) and the
conversation part (start date, memory notes), every message is stored exactly as received and replayed unchanged.
That keeps prompt caching effective (earlier turns are re-read at the cached rate) and keeps Claude's earlier
reasoning valid. Very long conversations are summarised into a new, linked conversation instead of being trimmed."""
import datetime
import json
import os
import time

import anthropic

from backend.store import Store
from backend.tools.registry import TOOLS, ToolBox

MODEL = "claude-opus-5-5"
MAX_TURNS = 12
ROLLOVER_TOKENS = 300_000  # context size at which the next question starts a linked conversation

MEMORY_TOOLS = [
    {
        "name": "remember",
        "description": "Save a note for future conversations when the user states a lasting preference, definition or fact "
                       "(e.g. 'when I say sales I mean excluding VAT', 'Pollard is a filler, not a raw material', "
                       "'our financial year starts in October'). scope 'user' = only for this person (applies at once); "
                       "'organisation' = for everyone in the company (an admin must approve it first). Do not save figures "
                       "that change over time.",
        "input_schema": {"type": "object", "properties": {
            "text": {"type": "string", "description": "The note, one clear sentence"},
            "scope": {"type": "string", "enum": ["user", "organisation"]}}, "required": ["text", "scope"]},
    },
    {
        "name": "forget",
        "description": "Remove one of this user's saved notes when they ask to forget it. Use the note id from 'Saved notes'.",
        "input_schema": {"type": "object", "properties": {"note_id": {"type": "integer"}}, "required": ["note_id"]},
    },
]

SYSTEM = """You are Tenrix Analyst, the business analyst for {company}. You answer managers' questions about their
business using their Odoo data, which you read only through your tools. This is an ongoing conversation: use earlier
questions and answers for context ("and October?", "same for Pembe").

Rules
- Every figure in your answer must come from a run_query result in this conversation. Never estimate or invent figures.
  You may reuse a figure from earlier in the conversation if the question is about the same thing.
- Find the data first (atlas_search, describe_model), then query. Use exact field names from describe_model.
- Filter on the right status: stock moves state = done; invoices/bills state = posted; ignore cancelled documents.
- Say the period, filters and units you used. Quantities of products whose unit is "kg" are kilograms.
- If the data cannot answer the question reliably, say so plainly and say what is missing. Do not guess.
- Answer in the language the question was asked in (English or Swahili). Be short: the answer first, then a small
  table if useful, then one line "Based on: ..." naming the data and the Odoo menu where staff can check it.
- Answers are read in a narrow chat window: tables at most 4 columns, short headers (e.g. "Owes", "Overdue"), short
  names, money in whole KES with thousands separators (18,574,300, no decimals) unless the user asks for cents;
  use KES 18.6M style in sentences. Put the total row last in bold.
- You can only read Odoo. If asked to change something, explain what would need to be done in Odoo.
- Saved notes below are the user's and company's standing instructions: follow them. When the user gives a lasting
  preference or definition, save it with the remember tool and say you saved it.

Company facts
- Company: {company}. Currency: {currency}. Financial year: {fiscal_year}.
{extra}"""

# Per-conversation part, sent after the shared part above. The shared part (with the tools) is identical for every user
# and conversation of a company, so it is cached once and re-read cheaply by everyone.
SYSTEM_CONV = """Conversation started: {today}.

Saved notes (id: note)
{notes}
{continued}"""


def _dump(blocks):
    return [b.model_dump(mode="json", exclude_unset=True) if hasattr(b, "model_dump") else b for b in blocks]


class Analyst:
    def __init__(self, toolbox: ToolBox, org: dict, store: Store, audit_path: str, client=None):
        self.tools = toolbox
        self.org = org
        self.store = store
        self.audit_path = audit_path
        self.client = client or anthropic.Anthropic()

    # ---------- conversation setup ----------
    def _system_for(self, user, summary=None):
        notes = self.store.active_memory(user)
        lines = "\n".join(f"- {n['id']}: {n['text']}{' (company-wide)' if n['scope'] == 'organisation' else ''}" for n in notes) or "- none yet"
        cont = f"\nThis conversation continues an earlier one. Summary of it:\n{summary}\n" if summary else ""
        static = SYSTEM.format(company=self.org["company"], currency=self.org["currency"],
                               fiscal_year=self.org.get("fiscal_year", "January to December"), extra=self.org.get("extra", ""))
        conv = SYSTEM_CONV.format(today=datetime.date.today().isoformat(), notes=lines, continued=cont)
        return json.dumps([static, conv])

    def start(self, user, summary=None, continued_from=None):
        cid = self.store.new_conversation(user, continued_from=continued_from, summary=summary)
        self.store.db.execute("UPDATE conversations SET summary = ? WHERE id = ?", (summary, cid))
        # freeze the system prompt for this conversation
        self.store.db.execute("CREATE TABLE IF NOT EXISTS conv_system (conv_id TEXT PRIMARY KEY, system TEXT)")
        self.store.db.execute("INSERT INTO conv_system VALUES (?, ?)", (cid, self._system_for(user, summary)))
        self.store.db.commit()
        return cid

    def _frozen_system(self, cid):
        """System blocks for a conversation. New conversations store [shared part, conversation part]; older ones stored
        one text, which is replayed unchanged so their cache and history stay valid."""
        raw = self.store.db.execute("SELECT system FROM conv_system WHERE conv_id = ?", (cid,)).fetchone()[0]
        parts = json.loads(raw) if raw.startswith('["') else [raw]
        blocks = [{"type": "text", "text": t} for t in parts]
        blocks[0]["cache_control"] = {"type": "ephemeral"}  # tools + shared part: one cache entry for the whole company
        return blocks

    def _summarise(self, cid):
        parts = []
        for m in self.store.messages(cid):
            c = m["content"]
            if isinstance(c, str):
                parts.append(f"USER: {c}")
            elif m["role"] == "assistant":
                txt = " ".join(b.get("text", "") for b in c if b.get("type") == "text").strip()
                if txt:
                    parts.append(f"ANALYST: {txt}")
        resp = self.client.messages.create(model=MODEL, max_tokens=4000, messages=[{"role": "user", "content":
            "Summarise this conversation between a manager and their business analyst so it can continue later: the "
            "questions, the key figures with their periods and filters, definitions agreed, and open follow-ups. Under 400 "
            "words.\n\n" + "\n\n".join(parts)}])
        return "".join(b.text for b in resp.content if b.type == "text")

    # ---------- one question ----------
    def ask(self, question: str, user: str, conv_id: str = None, on_progress=None):
        started = time.time()
        conv = self.store.conversation(conv_id) if conv_id else None
        if conv and conv["user"] != user:
            raise PermissionError("This conversation belongs to another user")
        if conv and (conv["closed"] or conv["last_context_tokens"] > ROLLOVER_TOKENS):
            summary = self._summarise(conv_id)
            self.store.close(conv_id)
            conv_id = self.start(user, summary=summary, continued_from=conv_id)
        elif not conv:
            conv_id = self.start(user)
        system = self._frozen_system(conv_id)
        history = self.store.messages(conv_id)
        today = datetime.date.today().isoformat()
        text = question if f"started: {today}" in system[-1]["text"] else f"(Today is {today}.)\n{question}"
        new = [{"role": "user", "content": text}]
        calls, usage = [], {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
        answer, stop, context = None, None, 0
        for _ in range(MAX_TURNS):
            resp = self.client.messages.create(model=MODEL, max_tokens=16000, system=system, tools=TOOLS + MEMORY_TOOLS,
                                               messages=history + new, cache_control={"type": "ephemeral"})
            for k in usage:
                usage[k] += getattr(resp.usage, k, 0) or 0
            context = (resp.usage.input_tokens or 0) + (resp.usage.cache_read_input_tokens or 0) + (resp.usage.cache_creation_input_tokens or 0)
            stop = resp.stop_reason
            new.append({"role": "assistant", "content": _dump(resp.content)})
            if stop == "refusal":
                answer = "I can't help with that request."
                break
            if stop == "pause_turn":
                continue
            uses = [b for b in resp.content if b.type == "tool_use"]
            if not uses:
                answer = "\n".join(b.text for b in resp.content if b.type == "text").strip()
                if stop == "max_tokens":
                    answer += "\n\n(The answer was cut short.)"
                break
            results = []
            for u in uses:
                if on_progress:
                    try:
                        on_progress(u.name, u.input)
                    except Exception:
                        pass  # feedback must never break the answer
                out, err = self._run_tool(u.name, u.input, user, conv_id)
                calls.append({"tool": u.name, "input": u.input, "error": err, "result_chars": len(out)})
                results.append({"type": "tool_result", "tool_use_id": u.id, "content": out[:60000], "is_error": err})
            new.append({"role": "user", "content": results})
        if answer is None:
            answer = "I could not finish this question within the allowed steps. Please ask a narrower question."
        if new[-1]["role"] == "user":  # never leave a dangling tool_result: the next turn must follow an assistant turn
            new.append({"role": "assistant", "content": [{"type": "text", "text": answer}]})
        self.store.append(conv_id, new, context_tokens=context, title=question[:80])
        record = {"at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "org": self.org["id"],
                  "user": user, "conversation": conv_id, "question": question, "answer": answer, "tools": calls,
                  "usage": usage, "context_tokens": context, "stop_reason": stop,
                  "seconds": round(time.time() - started, 1), "model": MODEL}
        os.makedirs(os.path.dirname(self.audit_path), exist_ok=True)
        with open(self.audit_path, "a") as f:
            f.write(json.dumps(record, default=str) + "\n")
        return record

    def _run_tool(self, name, args, user, conv_id):
        if name == "remember":
            scope = args.get("scope", "user")
            nid, status = self.store.add_memory(scope, args.get("text", ""), user, conv_id)
            msg = (f"Saved as note {nid}; it applies from the next conversation." if status == "active"
                   else f"Saved as note {nid} for the whole company; an admin must approve it before it applies.")
            return msg, False
        if name == "forget":
            ok, msg = self.store.forget(int(args.get("note_id", 0)), user)
            return msg, not ok
        return self.tools.execute(name, args)
