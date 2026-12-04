"""Tool registry. Add a tool = write a function + one entry in TOOLS."""
import ast
import datetime
import operator
import os
import re
from zoneinfo import ZoneInfo

DEFAULT_TZ = "Asia/Kolkata"  # override with the JARVIS_TIMEZONE variable


def _safe_eval(expr):
    ops = {
        ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod,
        ast.USub: operator.neg,
    }

    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in ops:
            return ops[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in ops:
            return ops[type(n.op)](ev(n.operand))
        raise ValueError("unsupported expression")

    return ev(ast.parse(expr, mode="eval").body)


def chat_line(chat):
    """One past chat as Jarvis sees it."""
    zone = ZoneInfo(DEFAULT_TZ)
    day = datetime.datetime.fromtimestamp(chat["updated"], zone).strftime("%d %b %Y")
    return f"- {day}: {chat['title']}. {chat['gist']} (keywords: {', '.join(chat['keywords'])})"


def search_notes(chats, query, limit=5):
    """Chats whose notes match the most words of the query; newest first on ties."""
    words = set(re.findall(r"\w{3,}", query.lower()))
    scored = []
    for chat in chats:
        if not chat.get("gist"):
            continue
        text = " ".join([chat["title"], chat["gist"], *chat["keywords"]]).lower()
        score = sum(w in text for w in words)
        if score or not words:
            scored.append((score, chat["updated"], chat))
    scored.sort(key=lambda x: x[:2], reverse=True)
    return [c for _, _, c in scored[:limit]]


def build_tools(memory):
    def get_time():
        name = os.environ.get("JARVIS_TIMEZONE", DEFAULT_TZ)
        try:
            now = datetime.datetime.now(ZoneInfo(name))
        except Exception:  # unknown zone name: fall back to UTC rather than fail
            now, name = datetime.datetime.now(datetime.timezone.utc), "UTC"
        return now.strftime("%A, %d %B %Y, %H:%M") + f" ({name})"

    def calculate(expression):
        try:
            return str(_safe_eval(expression))
        except Exception as e:
            return f"error: {e}"

    def remember(topic, fact):
        memory.remember(topic, fact)
        return "saved"

    def recall(query=""):
        return memory.recall(query) or "nothing found"

    def search_chats(query=""):
        found = search_notes(memory.list_chats(), query)
        return "\n".join(map(chat_line, found)) or "no matching past chats"

    def spec(name, desc, props, required):
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": desc,
                "parameters": {"type": "object", "properties": props, "required": required},
            },
        }

    s = {"type": "string"}
    schemas = [
        spec("get_time", "Get the current local date and time.", {}, []),
        spec("calculate", "Evaluate an arithmetic expression.", {"expression": s}, ["expression"]),
        spec("remember", "Save a durable fact about the user or their world.",
             {"topic": s, "fact": s}, ["topic", "fact"]),
        spec("recall", "Search saved facts by keyword (empty = most recent).", {"query": s}, []),
        spec("search_chats", "Search notes on past chats by keyword (empty = most recent).",
             {"query": s}, []),
    ]
    funcs = {"search_chats": search_chats, "get_time": get_time, "calculate": calculate, "remember": remember, "recall": recall}
    return schemas, funcs
