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


def settings(j, **body):
    return webapp.handle_update_settings(JSON, json.dumps(body), lambda: j)[0]


def read_settings(j):
    return webapp.handle_settings({}, lambda: j)[1]


def test_facts_can_be_listed_and_forgotten(jarvis):
    jarvis.memory.remember("food", "likes tea")
    jarvis.memory.remember("pet", "dog called Rex")
    facts = read_settings(jarvis)["facts"]
    assert [f["topic"] for f in facts] == ["pet", "food"]
    assert settings(jarvis, action="delete_fact", id=facts[0]["id"]) == 200
    assert [f["topic"] for f in read_settings(jarvis)["facts"]] == ["food"]
    assert "Rex" not in jarvis._system()


def test_custom_instructions_reach_the_model(jarvis, monkeypatch):
    assert read_settings(jarvis)["instructions"] == ""
    assert settings(jarvis, action="save_instructions", instructions=" Be blunt. ") == 200
    assert read_settings(jarvis)["instructions"] == "Be blunt."
    assert "Be blunt." in jarvis._system()
    assert settings(jarvis, action="save_instructions", instructions="x" * 1501) == 400
    assert settings(jarvis, action="save_instructions", instructions="") == 200
    assert "Be blunt." not in jarvis._system()
    assert settings(jarvis, action="nope", instructions="x") == 400
    monkeypatch.setenv("JARVIS_PASSWORD", "secret")
    assert webapp.handle_settings({}, lambda: jarvis)[0] == 401
    assert settings(jarvis, action="save_instructions", instructions="x") == 401


class NotesLLM:
    reply = '<think>hmm {x}</think> ```json {"title": "Trip to Goa", "keywords": ["Goa", "travel"], "gist": "Planning a Goa trip."} ```'

    def chat(self, messages, tools=None):
        if messages[0]["content"].startswith("You write memory notes"):
            return {"content": self.reply}
        return {"content": "ok"}


def test_chats_are_remembered_as_notes(jarvis):
    jarvis.llm = NotesLLM()
    a = send(jarvis, "i want to go to goa next month")[1]["chat_id"]
    assert manage(jarvis, action="digest", id=a) == 200
    chat = listing(jarvis)[0]
    assert (chat["title"], chat["keywords"]) == ("Trip to Goa", ["goa", "travel"])
    assert chat["noted"] == chat["updated"]
    assert jarvis.digest(a) is False  # nothing new: no second model call
    b = send(jarvis, "hello")[1]["chat_id"]
    assert "Planning a Goa trip." in jarvis._system(b)
    assert "Planning a Goa trip." not in jarvis._system(a)
    assert "Trip to Goa" in jarvis.funcs["search_chats"](query="goa travel")
    assert jarvis.funcs["search_chats"](query="cricket") == "no matching past chats"
    assert manage(jarvis, action="delete", id=a) == 200
    assert "Goa" not in jarvis._system(b)


def test_typed_title_survives_notes_and_bad_notes_are_ignored(jarvis):
    jarvis.llm = NotesLLM()
    a = send(jarvis, "goa")[1]["chat_id"]
    assert manage(jarvis, action="rename", id=a, title="My name") == 200
    assert jarvis.digest(a) is True
    assert listing(jarvis)[0]["title"] == "My name"
    send(jarvis, "more", a)
    jarvis.llm.reply = "sorry, no json"
    assert jarvis.digest(a) is False
    assert listing(jarvis)[0]["gist"] == "Planning a Goa trip."


def test_recalling_is_not_a_false_save_claim():
    from agent import CLAIM
    assert not CLAIM.search("Yeah, I remember you mentioning Goa.")
    assert CLAIM.search("I'll remember that.")
