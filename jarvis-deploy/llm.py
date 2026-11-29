"""Anthropic Messages API client.

The agent works with OpenAI-style messages internally; this class converts them
to Anthropic's format and converts the reply back, so agent.py stays simple."""
import json
import os

import requests

URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-haiku-5-5"  # cheap + supports tools; set JARVIS_MODEL to change


class AnthropicLLM:
    def __init__(self, api_key=None, model=None):
        key = api_key or os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("OPENROUTER_API_KEY")
        key = (key or "").strip().strip("\"'")
        if not key or key == "your-key-here":
            raise RuntimeError("No API key found. Put ANTHROPIC_API_KEY=... in .env")
        self.api_key = key
        self.model = model or os.environ.get("JARVIS_MODEL", DEFAULT_MODEL)

    @staticmethod
    def convert(messages):
        """OpenAI-style messages -> (system text, Anthropic messages)."""
        system, out = "", []
        for m in messages:
            role = m["role"]
            if role == "system":
                system += m["content"]
            elif role == "tool":
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"],
                         "content": m["content"]}
                last = out[-1] if out else None
                if last and last["role"] == "user" and isinstance(last["content"], list) \
                        and last["content"][0].get("type") == "tool_result":
                    last["content"].append(block)  # results of one turn share a message
                else:
                    out.append({"role": "user", "content": [block]})
            elif role == "assistant" and m.get("tool_calls"):
                blocks = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                for c in m["tool_calls"]:
                    blocks.append({
                        "type": "tool_use", "id": c["id"], "name": c["function"]["name"],
                        "input": json.loads(c["function"].get("arguments") or "{}"),
                    })
                out.append({"role": "assistant", "content": blocks})
            else:
                out.append({"role": role, "content": m["content"]})
        while out and out[0]["role"] == "assistant":  # API requires a user turn first
            out.pop(0)
        return system, out

    def chat(self, messages, tools=None):
        system, msgs = self.convert(messages)
        body = {"model": self.model, "max_tokens": 1024, "messages": msgs}
        if system:
            body["system"] = system
        if tools:
            body["tools"] = [
                {"name": t["function"]["name"],
                 "description": t["function"]["description"],
                 "input_schema": t["function"]["parameters"]}
                for t in tools
            ]
        r = requests.post(
            URL,
            headers={"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
            json=body,
            timeout=60,
        )
        r.raise_for_status()

        text, calls = "", []
        for b in r.json()["content"]:
            if b["type"] == "text":
                text += b["text"]
            elif b["type"] == "tool_use":
                calls.append({"id": b["id"], "type": "function",
                              "function": {"name": b["name"],
                                           "arguments": json.dumps(b["input"])}})
        msg = {"role": "assistant", "content": text or None}
        if calls:
            msg["tool_calls"] = calls
        return msg


class OpenAICompatLLM:
    """Chat client for OpenAI-compatible APIs (xAI Grok, NVIDIA NIM).

    The agent already speaks OpenAI-style messages and tool schemas, so nothing
    needs converting: messages and tools go out as they are."""

    def __init__(self, provider, api_key=None, model=None):
        if provider not in PROVIDERS:
            raise RuntimeError(f"Unknown JARVIS_PROVIDER '{provider}'. "
                               f"Use one of: anthropic, {', '.join(PROVIDERS)}")
        cfg = PROVIDERS[provider]
        key = api_key or os.environ.get(cfg["key_env"])
        key = (key or "").strip().strip("\"'")
        if not key or key == "your-key-here":
            raise RuntimeError(f"No API key found. Set {cfg['key_env']} "
                               f"(JARVIS_PROVIDER={provider}).")
        model = model or os.environ.get("JARVIS_MODEL", "")
        if not model.strip():
            raise RuntimeError(f"Set JARVIS_MODEL to a {cfg['label']} model id "
                               f"(see {cfg['models_hint']}).")
        self.url = cfg["url"]
        self.api_key = key
        self.model = model.strip()

    def chat(self, messages, tools=None):
        body = {"model": self.model, "max_tokens": 1024, "messages": messages}
        if tools:
            body["tools"] = tools
        r = requests.post(
            self.url,
            headers={"Authorization": f"Bearer {self.api_key}"},
            json=body,
            timeout=60,
        )
        if r.status_code in (404, 410):
            raise RuntimeError(self._model_unavailable(r.status_code))
        r.raise_for_status()
        m = r.json()["choices"][0]["message"]
        msg = {"role": "assistant", "content": m.get("content") or None}
        calls = [{"id": c["id"], "type": "function",
                  "function": {"name": c["function"]["name"],
                               "arguments": c["function"].get("arguments") or "{}"}}
                 for c in (m.get("tool_calls") or [])]
        if calls:
            msg["tool_calls"] = calls
        return msg


    def _model_unavailable(self, status):
        """Explain a dead model and list what this key can actually use."""
        msg = f"Model '{self.model}' is not available (error {status})."
        try:
            r = requests.get(self.url.rsplit("/chat/completions", 1)[0] + "/models",
                             headers={"Authorization": f"Bearer {self.api_key}"}, timeout=10)
            ids = sorted(m["id"] for m in r.json().get("data", []))
        except Exception:
            ids = []
        if ids:
            msg += f" {len(ids)} models on your key; set JARVIS_MODEL to one of: " \
                   + ", ".join(ids[:40]) + (" ..." if len(ids) > 40 else "")
        return msg


PROVIDERS = {
    "xai": {"label": "xAI Grok", "key_env": "XAI_API_KEY",
            "url": "https://api.x.ai/v1/chat/completions",
            "models_hint": "console.x.ai"},
    "nvidia": {"label": "NVIDIA", "key_env": "NVIDIA_API_KEY",
               "url": "https://integrate.api.nvidia.com/v1/chat/completions",
               "models_hint": "build.nvidia.com"},
}


def make_llm():
    """Pick the model provider from JARVIS_PROVIDER: anthropic (default), xai or nvidia."""
    provider = os.environ.get("JARVIS_PROVIDER", "anthropic").strip().lower() or "anthropic"
    if provider == "anthropic":
        return AnthropicLLM()
    return OpenAICompatLLM(provider)


HINTS = {
    401: "API key rejected - check the key for your JARVIS_PROVIDER",
    402: "No credit - check billing with your provider",
    403: "Key not allowed to use this model",
    404: "Model name not found - check JARVIS_MODEL",
    429: "Rate limited - wait a moment and retry",
}


def describe_http_error(e):
    code = e.response.status_code
    return f"[error {code}] {HINTS.get(code, '')}\n{e.response.text[:300]}".strip()
