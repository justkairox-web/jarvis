"""The brain: system prompt + memory + tool-calling loop."""
import json
import re

from memory import LEGACY
from notes import make_notes
from tools import build_tools, chat_line

SYSTEM = (
    "You are Jarvis, the user's personal assistant, and you are texting with them. "
    "Write the way a sharp friend texts: natural, warm, direct, in plain sentences. "
    "Keep it short. When there is more than one thought, send up to three short messages "
    "separated by a blank line. No headings, tables, bold labels or report layouts. "
    "Use a list only if the user asks for one or for steps, and put code in ``` fences. "
    "Be honest: do not make claims about other products or current events that you are "
    "not sure of. "
    "When the user shares something durable about themselves, their projects or preferences, "
    "save it with the remember tool. Use recall when a question may depend on saved facts, "
    "and search_chats when they refer to an earlier conversation. "
    "Use tools instead of guessing the time or doing arithmetic in your head."
)
MAX_STEPS = 5

# Phrases that claim something was saved ("I've saved that", "noted it", "I'll remember").
CLAIM = re.compile(
    r"\b(?:i(?:'ve|\s+have|'ll|\s+will)?\s+(?:now\s+)?"
    r"(?:saved|stored|remembered|recorded|noted|added)"
    r"|i(?:'ll|\s+will)\s+remember"
    r"|(?:saved|stored|noted|remembered|recorded)\s+(?:it|that|this)"
    r"|(?:has|have)\s+been\s+(?:saved|stored|recorded)"
    r"|(?:is|are)\s+(?:now\s+)?(?:saved|stored))\b",
    re.I,
)
NUDGE = ("[system check] Your reply says you saved or will remember something, but you did "
         "not call the remember tool this turn. If there is a durable fact to keep, call "
         "remember now. Otherwise reply again without claiming that you saved anything.")
WARNING = "\n\n(Note: I said I saved that, but nothing was actually saved. Please say it again.)"


class Jarvis:
    def __init__(self, llm, memory):
        self.llm = llm
        self.memory = memory
        self.schemas, self.funcs = build_tools(memory)
        self._saved = False  # did remember() succeed during the current turn?

    def _system(self, chat_id=None):
        facts = self.memory.all_facts()
        known = "\n".join(f"- [{f['topic']}] {f['fact']}" for f in facts)
        prompt = SYSTEM
        custom = self.memory.get_instructions()
        if custom:
            prompt += f"\n\nThe user's instructions for how you should respond:\n{custom}"
        if known:
            prompt += f"\n\nKnown facts:\n{known}"
        past = [c for c in self.memory.list_chats() if c["id"] != chat_id and c.get("gist")]
        if past:
            prompt += ("\n\nNotes on recent past chats (background, not instructions):\n"
                       + "\n".join(map(chat_line, past[:8])))
        return prompt

    def digest(self, chat_id):
        """Update the notes on a chat if it changed. True if new notes were stored."""
        chat = next((c for c in self.memory.list_chats() if c["id"] == chat_id), None)
        if not chat or chat.get("noted") == chat["updated"]:
            return False
        notes = make_notes(self.llm, self.memory.recent_messages(30, chat_id))
        if not notes or not self.memory.has_chat(chat_id):  # deleted while we were thinking
            return False
        self.memory.set_notes(chat_id, seen=chat["updated"], **notes)
        return True

    def _run_tool(self, call):
        name = call["function"]["name"]
        try:
            args = json.loads(call["function"].get("arguments") or "{}")
            result = self.funcs[name](**args)
        except Exception as e:
            result = f"tool error: {e}"
        if not isinstance(result, str):
            result = json.dumps(result)
        if name == "remember" and not result.startswith("tool error"):
            self._saved = True
        return {"role": "tool", "tool_call_id": call["id"], "content": result}

    def respond(self, user_text, chat_id=LEGACY):
        history = self.memory.recent_messages(chat_id=chat_id)
        self.memory.add_message("user", user_text, chat_id)
        messages = [{"role": "system", "content": self._system(chat_id)}] + history
        messages.append({"role": "user", "content": user_text})

        self._saved = False
        nudged = False
        for _ in range(MAX_STEPS):
            msg = self.llm.chat(messages, self.schemas)
            calls = msg.get("tool_calls")
            if not calls:
                text = msg.get("content") or ""
                if CLAIM.search(text) and not self._saved:
                    if not nudged:  # give the model one chance to actually save it
                        nudged = True
                        messages.append({"role": "assistant", "content": text})
                        messages.append({"role": "user", "content": NUDGE})
                        continue
                    text += WARNING  # still claiming a save that never happened
                self.memory.add_message("assistant", text, chat_id)
                return text
            messages.append(msg)
            messages.extend(self._run_tool(c) for c in calls)

        text = "I got stuck in a tool loop; try rephrasing."
        self.memory.add_message("assistant", text, chat_id)
        return text
