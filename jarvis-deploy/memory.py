"""SQLite-backed memory: conversation history + long-term facts."""
import json
import os
import sqlite3
import time
import uuid

import requests

# History saved before multiple chats existed lives in this chat.
LEGACY = "legacy"
LEGACY_TITLE = "Earlier chat"


def new_chat_id():
    return uuid.uuid4().hex


def make_title(text):
    text = " ".join(text.split())
    return text if len(text) <= 42 else text[:41].rstrip() + "\u2026"


class Memory:
    def __init__(self, path="jarvis.db"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                topic TEXT NOT NULL,
                fact TEXT NOT NULL
            );
            """
        )
        columns = [r["name"] for r in self.db.execute("PRAGMA table_info(messages)")]
        if "chat_id" not in columns:
            self.db.execute(
                "ALTER TABLE messages ADD COLUMN chat_id TEXT NOT NULL DEFAULT 'legacy'")
        self.db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS chats "
                        "(id TEXT PRIMARY KEY, title TEXT NOT NULL, updated REAL NOT NULL)")
        have = [r["name"] for r in self.db.execute("PRAGMA table_info(chats)")]
        for column, kind in (("keywords", "TEXT"), ("gist", "TEXT"), ("noted", "REAL"),
                             ("renamed", "INTEGER")):
            if column not in have:
                self.db.execute(f"ALTER TABLE chats ADD COLUMN {column} {kind}")
        self.db.commit()

    # --- chats and their history (user/assistant text turns only) ---
    def create_chat(self, first_message):
        chat_id = new_chat_id()
        self.db.execute("INSERT INTO chats (id, title, updated) VALUES (?, ?, ?)",
                        (chat_id, make_title(first_message), time.time()))
        self.db.commit()
        return chat_id

    def list_chats(self):
        """Newest activity first."""
        chats = {}
        for r in self.db.execute("SELECT * FROM chats"):
            chats[r["id"]] = {**dict(r), "keywords": json.loads(r["keywords"] or "[]"),
                              "gist": r["gist"] or "", "renamed": bool(r["renamed"])}
        last = self.db.execute(
            "SELECT MAX(ts) AS ts FROM messages WHERE chat_id = ?", (LEGACY,)).fetchone()["ts"]
        if last:
            old = chats.get(LEGACY, {"title": LEGACY_TITLE})
            chats[LEGACY] = {**old, "id": LEGACY, "updated": last}
        else:
            chats.pop(LEGACY, None)
        return sorted(chats.values(), key=lambda c: c["updated"], reverse=True)

    def has_chat(self, chat_id):
        return any(c["id"] == chat_id for c in self.list_chats())

    def _ensure_row(self, chat_id):
        self.db.execute("INSERT OR IGNORE INTO chats (id, title, updated) VALUES (?, ?, ?)",
                        (chat_id, LEGACY_TITLE, time.time()))

    def rename_chat(self, chat_id, title):
        self._ensure_row(chat_id)
        self.db.execute("UPDATE chats SET title = ?, renamed = 1 WHERE id = ?",
                        (make_title(title), chat_id))
        self.db.commit()

    def set_notes(self, chat_id, title, keywords, gist, seen):
        """Store what was understood from a chat. A title the user typed is kept."""
        self._ensure_row(chat_id)
        self.db.execute(
            "UPDATE chats SET title = CASE WHEN renamed THEN title ELSE ? END, "
            "keywords = ?, gist = ?, noted = ? WHERE id = ?",
            (make_title(title), json.dumps(keywords), gist, seen, chat_id))
        self.db.commit()

    def delete_chat(self, chat_id):
        self.db.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
        self.db.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
        self.db.commit()

    def add_message(self, role, content, chat_id=LEGACY):
        now = time.time()
        self.db.execute(
            "INSERT INTO messages (ts, role, content, chat_id) VALUES (?, ?, ?, ?)",
            (now, role, content, chat_id),
        )
        self.db.execute("UPDATE chats SET updated = ? WHERE id = ?", (now, chat_id))
        self.db.commit()

    def recent_messages(self, limit=20, chat_id=LEGACY):
        rows = self.db.execute(
            "SELECT role, content FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT ?",
            (chat_id, limit),
        ).fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    def clear_messages(self):
        """Delete every chat. Long-term facts are kept."""
        self.db.execute("DELETE FROM messages")
        self.db.execute("DELETE FROM chats")
        self.db.commit()

    # --- long-term facts ---
    def remember(self, topic, fact):
        self.db.execute(
            "INSERT INTO facts (ts, topic, fact) VALUES (?, ?, ?)",
            (time.time(), topic.strip().lower(), fact.strip()),
        )
        self.db.commit()

    def recall(self, query="", limit=10):
        q = f"%{query.strip().lower()}%"
        rows = self.db.execute(
            "SELECT topic, fact FROM facts WHERE topic LIKE ? OR lower(fact) LIKE ? "
            "ORDER BY id DESC LIMIT ?",
            (q, q, limit),
        ).fetchall()
        return [{"topic": r["topic"], "fact": r["fact"]} for r in rows]

    def all_facts(self, limit=30):
        return self.recall("", limit)

    def list_facts(self):
        """Every saved fact, newest first, with an id so it can be deleted."""
        rows = self.db.execute("SELECT id, topic, fact FROM facts ORDER BY id DESC")
        return [{"id": str(r["id"]), "topic": r["topic"], "fact": r["fact"]} for r in rows]

    def delete_fact(self, fact_id):
        self.db.execute("DELETE FROM facts WHERE CAST(id AS TEXT) = ?", (fact_id,))
        self.db.commit()

    # --- settings ---
    def get_instructions(self):
        row = self.db.execute("SELECT value FROM settings WHERE key = 'instructions'").fetchone()
        return row["value"] if row else ""

    def set_instructions(self, text):
        self.db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('instructions', ?)",
                        (text,))
        self.db.commit()


class RedisMemory:
    """Same interface as Memory, but stored in Upstash Redis (REST API),
    so it keeps working on Vercel where local files do not persist."""

    MAX_ITEMS = 500  # keep only the newest items per list

    def __init__(self, url, token):
        self.url, self.token = url.rstrip("/"), token

    def _cmd(self, *args):
        r = requests.post(
            self.url,
            headers={"Authorization": f"Bearer {self.token}"},
            json=list(args),
            timeout=15,
        )
        r.raise_for_status()
        data = r.json()
        if "error" in data:
            raise RuntimeError(f"Redis error: {data['error']}")
        return data["result"]

    def _push(self, key, item):
        self._cmd("RPUSH", key, json.dumps(item))
        self._cmd("LTRIM", key, str(-self.MAX_ITEMS), "-1")

    def _items(self, key, start, stop):
        return [json.loads(x) for x in (self._cmd("LRANGE", key, str(start), str(stop)) or [])]

    @staticmethod
    def _key(chat_id):
        return "jarvis:messages" if chat_id == LEGACY else f"jarvis:chat:{chat_id}"

    def _index(self):
        flat = self._cmd("HGETALL", "jarvis:chats") or []
        return {flat[i]: json.loads(flat[i + 1]) for i in range(0, len(flat), 2)}

    def _save_chat(self, chat_id, meta):
        meta = {k: v for k, v in meta.items() if k != "id"}
        self._cmd("HSET", "jarvis:chats", chat_id, json.dumps(meta))

    def create_chat(self, first_message):
        chat_id = new_chat_id()
        self._save_chat(chat_id, {"title": make_title(first_message), "updated": time.time()})
        return chat_id

    def list_chats(self):
        """Newest activity first."""
        index = self._index()
        last = self._items(self._key(LEGACY), -1, -1)
        if last:
            old = index.get(LEGACY, {"title": LEGACY_TITLE})
            index[LEGACY] = {**old, "updated": last[0]["ts"]}
        else:
            index.pop(LEGACY, None)
        chats = [{"keywords": [], "gist": "", "renamed": False, "noted": None, **v, "id": k}
                 for k, v in index.items()]
        return sorted(chats, key=lambda c: c["updated"], reverse=True)

    def has_chat(self, chat_id):
        return any(c["id"] == chat_id for c in self.list_chats())

    def _meta(self, chat_id):
        return self._index().get(chat_id) or {"title": LEGACY_TITLE, "updated": time.time()}

    def rename_chat(self, chat_id, title):
        self._save_chat(chat_id, {**self._meta(chat_id), "title": make_title(title),
                                  "renamed": True})

    def set_notes(self, chat_id, title, keywords, gist, seen):
        """Store what was understood from a chat. A title the user typed is kept."""
        meta = self._meta(chat_id)
        if not meta.get("renamed"):
            meta["title"] = make_title(title)
        self._save_chat(chat_id, {**meta, "keywords": keywords, "gist": gist, "noted": seen})

    def delete_chat(self, chat_id):
        self._cmd("DEL", self._key(chat_id))
        self._cmd("HDEL", "jarvis:chats", chat_id)

    def add_message(self, role, content, chat_id=LEGACY):
        now = time.time()
        self._push(self._key(chat_id), {"ts": now, "role": role, "content": content})
        if chat_id != LEGACY:
            old = self._index().get(chat_id)
            if old:
                self._save_chat(chat_id, {**old, "updated": now})

    def recent_messages(self, limit=20, chat_id=LEGACY):
        return [{"role": m["role"], "content": m["content"]}
                for m in self._items(self._key(chat_id), -limit, -1)]

    def clear_messages(self):
        """Delete every chat. Long-term facts are kept."""
        for chat_id in set(self._index()) | {LEGACY}:
            self._cmd("DEL", self._key(chat_id))
        self._cmd("DEL", "jarvis:chats")

    def remember(self, topic, fact):
        self._push("jarvis:facts", {"ts": time.time(), "topic": topic.strip().lower(),
                                     "fact": fact.strip()})

    def recall(self, query="", limit=10):
        q = query.strip().lower()
        hits = [f for f in reversed(self._items("jarvis:facts", 0, -1))
                if q in f["topic"] or q in f["fact"].lower()]
        return [{"topic": f["topic"], "fact": f["fact"]} for f in hits[:limit]]

    def all_facts(self, limit=30):
        return self.recall("", limit)

    def list_facts(self):
        """Every saved fact, newest first. The save time doubles as its id."""
        return [{"id": repr(f["ts"]), "topic": f["topic"], "fact": f["fact"]}
                for f in reversed(self._items("jarvis:facts", 0, -1))]

    def delete_fact(self, fact_id):
        for raw in self._cmd("LRANGE", "jarvis:facts", "0", "-1") or []:
            if repr(json.loads(raw)["ts"]) == fact_id:
                self._cmd("LREM", "jarvis:facts", "1", raw)
                return

    # --- settings ---
    def get_instructions(self):
        return self._cmd("GET", "jarvis:instructions") or ""

    def set_instructions(self, text):
        self._cmd("SET", "jarvis:instructions", text)


def make_memory():
    """Redis if its settings exist (Vercel), otherwise a local SQLite file."""
    url = os.environ.get("UPSTASH_REDIS_REST_URL") or os.environ.get("KV_REST_API_URL")
    token = os.environ.get("UPSTASH_REDIS_REST_TOKEN") or os.environ.get("KV_REST_API_TOKEN")
    if url and token:
        return RedisMemory(url, token)
    if os.environ.get("VERCEL"):
        raise RuntimeError("No database connected. In Vercel, add an Upstash Redis store "
                           "to this project (Storage tab) and redeploy.")
    return Memory(os.environ.get("JARVIS_DB", "jarvis.db"))
