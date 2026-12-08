"""Conversations and memory, one SQLite file per organisation (Postgres later, same shape).

- Conversations are append-only: every message (including Claude's thinking and tool calls) is stored exactly as sent
  or received and replayed unchanged, so prompt caching keeps working and thinking blocks stay valid.
- Memory notes persist across conversations. User notes apply at once; organisation notes start as 'pending' and
  apply only after an admin approves them."""
import datetime
import json
import os
import sqlite3
import uuid

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
  id TEXT PRIMARY KEY, user TEXT NOT NULL, title TEXT, created TEXT, updated TEXT,
  continued_from TEXT, summary TEXT, last_context_tokens INTEGER DEFAULT 0, closed INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS messages (
  conv_id TEXT NOT NULL, seq INTEGER NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, created TEXT,
  PRIMARY KEY (conv_id, seq));
CREATE TABLE IF NOT EXISTS memory (
  id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, user TEXT, text TEXT NOT NULL,
  status TEXT NOT NULL, created TEXT, created_by TEXT, source_conv TEXT, decided_by TEXT, decided TEXT);
"""


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # ---------- conversations ----------
    def new_conversation(self, user, title=None, continued_from=None, summary=None):
        cid = uuid.uuid4().hex[:12]
        self.db.execute("INSERT INTO conversations (id, user, title, created, updated, continued_from, summary) VALUES (?,?,?,?,?,?,?)",
                        (cid, user, title, now(), now(), continued_from, summary))
        self.db.commit()
        return cid

    def conversation(self, cid):
        r = self.db.execute("SELECT * FROM conversations WHERE id = ?", (cid,)).fetchone()
        return dict(r) if r else None

    def conversations(self, user, limit=20):
        return [dict(r) for r in self.db.execute(
            "SELECT id, title, updated, continued_from, closed FROM conversations WHERE user = ? ORDER BY updated DESC LIMIT ?",
            (user, limit))]

    def messages(self, cid):
        return [{"role": r["role"], "content": json.loads(r["content"])}
                for r in self.db.execute("SELECT role, content FROM messages WHERE conv_id = ? ORDER BY seq", (cid,))]

    def append(self, cid, new_messages, context_tokens=None, title=None):
        seq = self.db.execute("SELECT COALESCE(MAX(seq), -1) FROM messages WHERE conv_id = ?", (cid,)).fetchone()[0]
        for m in new_messages:
            seq += 1
            self.db.execute("INSERT INTO messages (conv_id, seq, role, content, created) VALUES (?,?,?,?,?)",
                            (cid, seq, m["role"], json.dumps(m["content"], default=str), now()))
        sets, args = ["updated = ?"], [now()]
        if context_tokens is not None:
            sets.append("last_context_tokens = ?")
            args.append(context_tokens)
        if title:
            sets.append("title = COALESCE(title, ?)")
            args.append(title)
        self.db.execute(f"UPDATE conversations SET {', '.join(sets)} WHERE id = ?", (*args, cid))
        self.db.commit()

    def close(self, cid):
        self.db.execute("UPDATE conversations SET closed = 1 WHERE id = ?", (cid,))
        self.db.commit()

    # ---------- memory ----------
    def add_memory(self, scope, text, user, conv_id=None):
        status = "active" if scope == "user" else "pending"
        cur = self.db.execute("INSERT INTO memory (scope, user, text, status, created, created_by, source_conv) VALUES (?,?,?,?,?,?,?)",
                              (scope, user if scope == "user" else None, text.strip(), status, now(), user, conv_id))
        self.db.commit()
        return cur.lastrowid, status

    def forget(self, note_id, user):
        r = self.db.execute("SELECT scope, user FROM memory WHERE id = ?", (note_id,)).fetchone()
        if not r:
            return False, "No such note"
        if r["scope"] == "user" and r["user"] != user:
            return False, "That note belongs to someone else"
        if r["scope"] == "organisation":
            return False, "Company-wide notes can only be removed by an admin"
        self.db.execute("UPDATE memory SET status = 'removed', decided_by = ?, decided = ? WHERE id = ?", (user, now(), note_id))
        self.db.commit()
        return True, "Removed"

    def decide(self, note_id, approve, admin):
        self.db.execute("UPDATE memory SET status = ?, decided_by = ?, decided = ? WHERE id = ? AND status = 'pending'",
                        ("active" if approve else "rejected", admin, now(), note_id))
        self.db.commit()

    def active_memory(self, user):
        return [dict(r) for r in self.db.execute(
            "SELECT id, scope, text FROM memory WHERE status = 'active' AND (scope = 'organisation' OR user = ?) ORDER BY id", (user,))]

    def pending_memory(self):
        return [dict(r) for r in self.db.execute("SELECT id, text, created_by, created FROM memory WHERE status = 'pending' ORDER BY id")]
