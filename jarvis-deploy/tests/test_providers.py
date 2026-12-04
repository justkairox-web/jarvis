import importlib.util
import os
import sys

import pytest

HERE = os.path.dirname(__file__)
ROOT = os.path.join(HERE, "..")
sys.path.insert(0, ROOT)

import llm as llm_mod
from llm import AnthropicLLM, OpenAICompatLLM, make_llm


def test_every_vercel_function_lives_in_api():
    # Regression: clear.py once sat outside api/, so /api/clear 404'd on Vercel.
    for name in ("chat", "history", "chats", "settings"):
        path = os.path.join(ROOT, "api", f"{name}.py")
        assert os.path.exists(path), f"missing api/{name}.py"
        spec = importlib.util.spec_from_file_location(f"api_{name}", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        assert hasattr(mod.handler, "do_POST") or hasattr(mod.handler, "do_GET")
    assert not os.path.exists(os.path.join(ROOT, "clear.py"))


def test_make_llm_defaults_to_anthropic(monkeypatch):
    monkeypatch.delenv("JARVIS_PROVIDER", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert isinstance(make_llm(), AnthropicLLM)


@pytest.mark.parametrize("provider,key_env,host", [
    ("xai", "XAI_API_KEY", "api.x.ai"),
    ("nvidia", "NVIDIA_API_KEY", "integrate.api.nvidia.com"),
])
def test_make_llm_picks_openai_compatible_provider(monkeypatch, provider, key_env, host):
    monkeypatch.setenv("JARVIS_PROVIDER", provider)
    monkeypatch.setenv(key_env, "secret")
    monkeypatch.setenv("JARVIS_MODEL", "some-model")
    llm = make_llm()
    assert isinstance(llm, OpenAICompatLLM)
    assert host in llm.url and llm.model == "some-model"


def test_missing_key_or_model_is_a_clear_error(monkeypatch):
    monkeypatch.setenv("JARVIS_PROVIDER", "xai")
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="XAI_API_KEY"):
        make_llm()
    monkeypatch.setenv("XAI_API_KEY", "secret")
    monkeypatch.delenv("JARVIS_MODEL", raising=False)
    with pytest.raises(RuntimeError, match="JARVIS_MODEL"):
        make_llm()
    monkeypatch.setenv("JARVIS_PROVIDER", "bogus")
    with pytest.raises(RuntimeError, match="Unknown JARVIS_PROVIDER"):
        make_llm()


class FakeResp:
    status_code = 200

    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def test_openai_compat_chat_sends_bearer_and_parses_tool_calls(monkeypatch):
    seen = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        seen.update(url=url, headers=headers, body=json)
        return FakeResp({"choices": [{"message": {
            "role": "assistant", "content": "", "reasoning_content": "ignored",
            "tool_calls": [{"id": "c1", "type": "function",
                            "function": {"name": "get_time", "arguments": "{}"}}]}}]})

    monkeypatch.setattr(llm_mod.requests, "post", fake_post)
    llm = OpenAICompatLLM("nvidia", api_key="nvapi-x", model="m")
    tools = [{"type": "function", "function": {"name": "get_time"}}]
    msg = llm.chat([{"role": "user", "content": "hi"}], tools)

    assert seen["headers"]["Authorization"] == "Bearer nvapi-x"
    assert seen["body"]["model"] == "m" and seen["body"]["tools"] == tools
    assert msg == {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function",
         "function": {"name": "get_time", "arguments": "{}"}}]}


def test_openai_compat_plain_reply(monkeypatch):
    monkeypatch.setattr(llm_mod.requests, "post", lambda *a, **k: FakeResp(
        {"choices": [{"message": {"role": "assistant", "content": "hello"}}]}))
    msg = OpenAICompatLLM("xai", api_key="k", model="m").chat([{"role": "user", "content": "hi"}])
    assert msg == {"role": "assistant", "content": "hello"}


def test_dead_model_lists_available_models(monkeypatch):
    class Dead:
        status_code = 410

    monkeypatch.setattr(llm_mod.requests, "post", lambda *a, **k: Dead())
    monkeypatch.setattr(llm_mod.requests, "get", lambda *a, **k: FakeResp(
        {"data": [{"id": "b/model"}, {"id": "a/model"}]}))
    llm = OpenAICompatLLM("nvidia", api_key="k", model="old/model")
    with pytest.raises(RuntimeError) as e:
        llm.chat([{"role": "user", "content": "hi"}])
    assert "old/model" in str(e.value) and "a/model, b/model" in str(e.value)
