"""Chat backends: Ollama and any OpenAI-compatible server (mlx_lm, vLLM, LM Studio, llama.cpp...).

Configured with environment variables. The meaning check can use a different
(stronger) model than the rewriter; each VERIFY_ variable falls back to the
main one.

  HUMANIZER_PROVIDER   ollama | openai          (default ollama)
  HUMANIZER_BASE_URL   server URL               (default http://localhost:11434 for ollama)
  HUMANIZER_MODEL      model name               (default qwen3:latest)
  HUMANIZER_API_KEY    bearer token, if the server needs one

  HUMANIZER_VERIFY_PROVIDER / _BASE_URL / _MODEL / _API_KEY   same, for the meaning check
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

import httpx

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


def strip_thinking(text: str) -> str:
    text = _THINK.sub("", text)
    # Some servers drop the opening tag and return "reasoning...</think>answer".
    if "</think>" in text:
        text = text.split("</think>", 1)[1]
    return text.strip()


def parse_json(text: str) -> dict:
    """Parse a JSON object from model output, tolerating fences or stray prose."""
    text = strip_thinking(text)
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        a, b = text.find("{"), text.rfind("}")
        if a != -1 and b > a:
            return json.loads(text[a:b + 1])
        raise


@dataclass
class ChatClient:
    provider: str
    base_url: str
    model: str
    api_key: str | None = None
    timeout: float = 300.0

    @classmethod
    def from_env(cls, role: str = "") -> "ChatClient":
        """role="" for the rewriter, "VERIFY" for the meaning check."""
        def get(name: str, default: str | None = None) -> str | None:
            if role:
                v = os.environ.get(f"HUMANIZER_{role}_{name}")
                if v:
                    return v
            return os.environ.get(f"HUMANIZER_{name}", default)

        provider = (get("PROVIDER", "ollama") or "ollama").lower()
        default_url = os.environ.get("OLLAMA_HOST", "http://localhost:11434") if provider == "ollama" else None
        base_url = get("BASE_URL", default_url)
        if not base_url:
            raise RuntimeError(f"HUMANIZER_{role + '_' if role else ''}BASE_URL is required for provider '{provider}'")
        return cls(provider, base_url.rstrip("/"), get("MODEL", "qwen3:latest"), get("API_KEY"))

    def describe(self) -> str:
        return f"{self.provider}:{self.model}@{self.base_url}"

    def chat(self, system: str, user: str, temperature: float = 0.4, schema: dict | None = None) -> str:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        if self.provider == "ollama":
            return self._ollama(messages, temperature, schema)
        if self.provider in ("openai", "openai-compatible"):
            return self._openai(messages, temperature, schema)
        raise RuntimeError(f"unknown provider '{self.provider}' (use ollama or openai)")

    def chat_json(self, system: str, user: str, schema: dict) -> dict:
        raw = self.chat(system, user, temperature=0, schema=schema)
        try:
            return parse_json(raw)
        except json.JSONDecodeError as e:
            raise RuntimeError(f"{self.describe()} returned invalid JSON: {raw[:200]!r}") from e

    # ---- backends ----

    def _post(self, path: str, payload: dict) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        return httpx.post(f"{self.base_url}{path}", json=payload, headers=headers, timeout=self.timeout)

    def _ollama(self, messages: list[dict], temperature: float, schema: dict | None) -> str:
        payload = {"model": self.model, "stream": False, "think": False, "messages": messages,
                   "options": {"temperature": temperature, "num_ctx": 16384}}
        if schema:
            payload["format"] = schema
        try:
            r = self._post("/api/chat", payload)
            r.raise_for_status()
            return strip_thinking(r.json()["message"]["content"])
        except (httpx.HTTPError, KeyError) as e:
            raise RuntimeError(f"request to {self.describe()} failed: {e}") from e

    def _openai(self, messages: list[dict], temperature: float, schema: dict | None) -> str:
        base = "" if self.base_url.endswith("/v1") else "/v1"
        payload: dict = {"model": self.model, "messages": messages, "temperature": temperature,
                         "max_tokens": 4096, "chat_template_kwargs": {"enable_thinking": False}}
        if schema:
            payload["response_format"] = {"type": "json_schema",
                                          "json_schema": {"name": "result", "schema": schema}}
            # Not every server enforces schemas; spell it out in the prompt too.
            messages[-1] = {**messages[-1], "content": messages[-1]["content"]
                            + "\n\nReturn a JSON object matching this schema:\n" + json.dumps(schema)}
        try:
            r = self._post(f"{base}/chat/completions", payload)
            if r.status_code in (400, 422) and ("response_format" in payload or "chat_template_kwargs" in payload):
                # Server rejected an optional field; retry with the plain request.
                payload.pop("response_format", None)
                payload.pop("chat_template_kwargs", None)
                r = self._post(f"{base}/chat/completions", payload)
            r.raise_for_status()
            return strip_thinking(r.json()["choices"][0]["message"]["content"] or "")
        except (httpx.HTTPError, KeyError, IndexError) as e:
            detail = ""
            if isinstance(e, httpx.HTTPStatusError):
                detail = f": {e.response.text[:200]}"
            raise RuntimeError(f"request to {self.describe()} failed: {e}{detail}") from e
