import httpx
import pytest

from humanizer.llm import ChatClient, parse_json, strip_thinking


def test_strip_thinking_variants():
    assert strip_thinking("<think>x</think>\nanswer") == "answer"
    assert strip_thinking("reasoning without opener</think>answer") == "answer"
    assert strip_thinking("plain") == "plain"


def test_parse_json_tolerates_fences_and_prose():
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json('Sure, here it is: {"a": 2} hope that helps') == {"a": 2}
    assert parse_json('<think>hmm</think>{"a": 3}') == {"a": 3}


def test_from_env_verify_falls_back_to_main(monkeypatch):
    for k in ("PROVIDER", "BASE_URL", "MODEL", "API_KEY"):
        monkeypatch.delenv(f"HUMANIZER_{k}", raising=False)
        monkeypatch.delenv(f"HUMANIZER_VERIFY_{k}", raising=False)
    monkeypatch.setenv("HUMANIZER_MODEL", "small")
    monkeypatch.setenv("HUMANIZER_VERIFY_PROVIDER", "openai")
    monkeypatch.setenv("HUMANIZER_VERIFY_BASE_URL", "http://box:8000/")
    monkeypatch.setenv("HUMANIZER_VERIFY_MODEL", "big")
    monkeypatch.setenv("HUMANIZER_VERIFY_API_KEY", "k")
    main, ver = ChatClient.from_env(), ChatClient.from_env("VERIFY")
    assert (main.provider, main.model, main.api_key) == ("ollama", "small", None)
    assert (ver.provider, ver.base_url, ver.model, ver.api_key) == ("openai", "http://box:8000", "big", "k")


def test_openai_requires_base_url(monkeypatch):
    monkeypatch.setenv("HUMANIZER_PROVIDER", "openai")
    monkeypatch.delenv("HUMANIZER_BASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="BASE_URL"):
        ChatClient.from_env()


class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, str(body)

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("err", request=None, response=self)


def test_openai_retries_without_optional_fields(monkeypatch):
    calls = []

    def fake_post(url, json, headers, timeout):
        calls.append((url, dict(json), headers))
        if "response_format" in json:
            return FakeResponse(400, {"error": "unsupported"})
        return FakeResponse(200, {"choices": [{"message": {"content": '<think>x</think>{"ok": true}'}}]})

    monkeypatch.setattr(httpx, "post", fake_post)
    c = ChatClient("openai", "http://box:8000", "big", api_key="secret")
    assert c.chat_json("s", "u", {"type": "object"}) == {"ok": True}
    assert len(calls) == 2
    assert calls[0][0] == "http://box:8000/v1/chat/completions"
    assert calls[0][2] == {"Authorization": "Bearer secret"}
    assert "response_format" not in calls[1][1] and "chat_template_kwargs" not in calls[1][1]
