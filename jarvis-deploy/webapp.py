"""Request logic shared by the local server (web.py) and the Vercel functions (api/).
Each handler returns (status_code, dict) so it is easy to test."""
import hmac
import json
import os
import re
from urllib.parse import parse_qs, urlsplit

import requests

from agent import Jarvis
from llm import describe_http_error, make_llm
from memory import make_memory

_cached = None
CHAT_ID = re.compile(r"legacy|[0-9a-f]{32}")


def _valid_id(chat_id):
    return isinstance(chat_id, str) and bool(CHAT_ID.fullmatch(chat_id))


def get_jarvis():
    global _cached
    if _cached is None:
        _cached = Jarvis(make_llm(), make_memory())
    return _cached


def _lower(headers):
    return {k.lower(): v for k, v in headers.items()}


def _auth_error(headers):
    """None if allowed. On Vercel a password is mandatory (fails closed)."""
    expected = os.environ.get("JARVIS_PASSWORD", "")
    if not expected and not os.environ.get("VERCEL"):
        return None  # running locally with no password set
    if not expected:
        return 500, {"error": "Server has no JARVIS_PASSWORD set. Add it in Vercel: "
                              "Settings > Environment Variables, then redeploy."}
    given = _lower(headers).get("x-jarvis-password", "")
    if not hmac.compare_digest(given.encode(), expected.encode()):
        return 401, {"error": "Wrong or missing password."}
    return None


def _storage(work):
    try:
        return work()
    except RuntimeError as e:
        return 500, {"error": str(e)}
    except requests.RequestException as e:
        return 502, {"error": f"Storage error: {e}"}


def handle_history(headers, path, factory=get_jarvis):
    """GET /api/history?chat=<id> : the messages of one chat."""
    err = _auth_error(headers)
    if err:
        return err
    chat_id = parse_qs(urlsplit(path).query).get("chat", [""])[0]
    if not _valid_id(chat_id):
        return 400, {"error": "bad request"}
    return _storage(lambda: (200, {"messages": factory().memory.recent_messages(200, chat_id)}))


def handle_chats(headers, factory=get_jarvis):
    """GET /api/chats : the list for the sidebar."""
    err = _auth_error(headers)
    if err:
        return err
    return _storage(lambda: (200, {
        "chats": factory().memory.list_chats(),
        "user": os.environ.get("JARVIS_USER_NAME", "You"),
    }))


def handle_manage(headers, raw_body, factory=get_jarvis):
    """POST /api/chats : rename, delete or take notes on chats. Long-term facts are never touched."""
    err = _auth_error(headers)
    if err:
        return err
    # Same cross-site protection as handle_chat: only accept JSON posts.
    if "application/json" not in _lower(headers).get("content-type", ""):
        return 400, {"error": "bad request"}
    try:
        data = json.loads(raw_body)
        action = data["action"]
        chat_id = data.get("id")
        title = str(data.get("title", "")).strip()
    except Exception:
        return 400, {"error": "bad request"}
    if action not in ("rename", "delete", "delete_all", "digest"):
        return 400, {"error": "bad request"}
    if action != "delete_all" and not _valid_id(chat_id):
        return 400, {"error": "bad request"}
    if action == "rename" and not title:
        return 400, {"error": "empty title"}

    def work():
        jarvis = factory()
        memory = jarvis.memory
        if action == "digest":
            return 200, {"ok": True, "updated": jarvis.digest(chat_id)}
        if action == "delete_all":
            memory.clear_messages()
        elif action == "delete":
            memory.delete_chat(chat_id)
        elif not memory.has_chat(chat_id):
            return 404, {"error": "That chat no longer exists."}
        else:
            memory.rename_chat(chat_id, title)
        return 200, {"ok": True}

    return _storage(work)


MAX_INSTRUCTIONS = 1500


def handle_settings(headers, factory=get_jarvis):
    """GET /api/settings : saved facts and custom instructions."""
    err = _auth_error(headers)
    if err:
        return err

    def work():
        memory = factory().memory
        return 200, {"facts": memory.list_facts(), "instructions": memory.get_instructions()}

    return _storage(work)


def handle_update_settings(headers, raw_body, factory=get_jarvis):
    """POST /api/settings : delete one fact, or save the custom instructions."""
    err = _auth_error(headers)
    if err:
        return err
    if "application/json" not in _lower(headers).get("content-type", ""):
        return 400, {"error": "bad request"}
    try:
        data = json.loads(raw_body)
        action = data["action"]
        value = data["id" if action == "delete_fact" else "instructions"]
        assert action in ("delete_fact", "save_instructions") and isinstance(value, str)
    except Exception:
        return 400, {"error": "bad request"}
    if action == "save_instructions" and len(value) > MAX_INSTRUCTIONS:
        return 400, {"error": f"Keep instructions under {MAX_INSTRUCTIONS} characters."}

    def work():
        memory = factory().memory
        if action == "delete_fact":
            memory.delete_fact(value)
        else:
            memory.set_instructions(value.strip())
        return 200, {"ok": True}

    return _storage(work)


def handle_chat(headers, raw_body, factory=get_jarvis):
    err = _auth_error(headers)
    if err:
        return err
    # Requiring JSON stops other websites from posting to this server from a browser.
    if "application/json" not in _lower(headers).get("content-type", ""):
        return 400, {"error": "bad request"}
    try:
        data = json.loads(raw_body)
        text = data["message"].strip()
        chat_id = data.get("chat_id")
    except Exception:
        return 400, {"error": "bad request"}
    if not text:
        return 400, {"error": "empty message"}
    if chat_id is not None and not _valid_id(chat_id):
        return 400, {"error": "bad request"}
    extra = {}  # returned even on errors, so a retry stays in the same chat
    try:
        jarvis = factory()
        if chat_id is None:
            chat_id = jarvis.memory.create_chat(text)
        elif not jarvis.memory.has_chat(chat_id):
            return 404, {"error": "That chat was deleted. Start a new one."}
        extra["chat_id"] = chat_id
        return 200, {"reply": jarvis.respond(text, chat_id), **extra}
    except requests.HTTPError as e:
        return 502, {"error": describe_http_error(e), **extra}
    except requests.RequestException as e:
        return 502, {"error": f"Network error: {e}", **extra}
    except RuntimeError as e:
        return 500, {"error": str(e), **extra}


def send_json(h, code, body):
    data = json.dumps(body).encode()
    h.send_response(code)
    h.send_header("Content-Type", "application/json; charset=utf-8")
    h.send_header("Content-Length", str(len(data)))
    h.send_header("Cache-Control", "no-store")
    h.end_headers()
    h.wfile.write(data)
