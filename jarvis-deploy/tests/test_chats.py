import json
import os
import sqlite3
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import memory as memory_mod
import webapp
from agent import Jarvis
from memory import Memory, RedisMemory
from test_hosted import EchoLLM, FakeRedis

JSON = {"Content-Type": "application/json"}


@pytest.fixture(params=["sqlite", "redis"])
def jarvis(request, monkeypatch):
    for k in ("JARVIS_PASSWORD", "VERCEL"):
        monkeypatch.delenv(k, raising=False)
    if request.param == "sqlite":
        mem = Memory(os.path.join(tempfile.mkdtemp(), "c.db"))
    else:
        monkeypatch.setattr(memory_mod.requests, "post", FakeRedis().post)
        mem = RedisMemory("https://x.upstash.io", "tok")
    return Jarvis(EchoLLM(), mem)


def send(j, text, chat_id=None):
    return webapp.handle_chat(JSON, json.dumps({"message": text, "chat_id": chat_id}), lambda: j)


def manage(j, **body):
    return webapp.handle_manage(JSON, json.dumps(body), lambda: j)[0]


def listing(j):
    return webapp.handle_chats({}, lambda: j)[1]["chats"]


def test_chats_stay_separate_and_can_be_managed(jarvis):
    a = send(jarvis, "first topic")[1]["chat_id"]
    b = send(jarvis, "second topic")[1]["chat_id"]
    assert a != b
    send(jarvis, "more", a)
    assert [c["id"] for c in listing(jarvis)] == [a, b]  # latest activity first
    assert len(jarvis.memory.recent_messages(50, a)) == 4
    assert len(jarvis.memory.recent_messages(50, b)) == 2
    assert manage(jarvis, action="rename", id=b, title="Renamed") == 200
    assert listing(jarvis)[1]["title"] == "Renamed"
    jarvis.memory.remember("food", "likes tea")
    assert manage(jarvis, action="delete", id=a) == 200
    assert [c["id"] for c in listing(jarvis)] == [b]
    assert send(jarvis, "late", a)[0] == 404
    assert manage(jarvis, action="delete_all") == 200
    assert listing(jarvis) == []
    assert jarvis.memory.all_facts()


def test_old_history_appears_as_earlier_chat(jarvis):
    jarvis.respond("from before")
    assert [(c["id"], c["title"]) for c in listing(jarvis)] == [("legacy", "Earlier chat")]
    assert send(jarvis, "again", "legacy")[0] == 200
    assert manage(jarvis, action="rename", id="legacy", title="Old") == 200
    assert listing(jarvis)[0]["title"] == "Old"
    assert manage(jarvis, action="delete", id="legacy") == 200
    assert listing(jarvis) == []


def test_bad_input_and_password(jarvis, monkeypatch):
    assert send(jarvis, "x", "../facts")[0] == 400
    assert manage(jarvis, action="delete", id="jarvis:facts") == 400
    assert manage(jarvis, action="nope") == 400
    monkeypatch.setenv("JARVIS_PASSWORD", "secret")
    assert webapp.handle_chats({}, lambda: jarvis)[0] == 401
    assert manage(jarvis, action="delete_all") == 401


def test_existing_database_is_upgraded():
    path = os.path.join(tempfile.mkdtemp(), "old.db")
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, "
               "ts REAL NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL)")
    db.execute("INSERT INTO messages (ts, role, content) VALUES (1, 'user', 'old')")
    db.commit()
    db.close()
    assert Memory(path).recent_messages() == [{"role": "user", "content": "old"}]
