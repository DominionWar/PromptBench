"""Adapters that turn one rendered prompt into one answer with token counts."""

from __future__ import annotations

import ipaddress
import json
import os
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from promptbench import PromptBenchError
from promptbench.project import Model

RETRY = {408, 409, 429, 500, 502, 503, 504, 529}
_DEFAULTS = {
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "anthropic": ("https://api.anthropic.com", "ANTHROPIC_API_KEY"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta", "GEMINI_API_KEY"),
    "ollama": ("http://127.0.0.1:11434", ""),
}


class ProviderError(Exception):
    """One request failed. The run continues and records the reason."""


@dataclass(frozen=True)
class Answer:
    text: str
    latency_ms: float
    input_tokens: int | None
    output_tokens: int | None
    finish: str = ""


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _openai(model: Model, system: str, user: str) -> tuple[str, dict[str, Any]]:
    # OpenAI replaced max_tokens; compatible servers mostly still expect it.
    limit = "max_completion_tokens" if urlsplit(model.base_url).hostname == "api.openai.com" else "max_tokens"
    messages = [{"role": "system", "content": system}] if system else []
    body = {"model": model.model, "messages": [*messages, {"role": "user", "content": user}], limit: model.max_tokens}
    return "/chat/completions", body


def _read_openai(data: Any) -> tuple[str, Any, Any, str]:
    choice, usage = data["choices"][0], data.get("usage") or {}
    text = choice["message"].get("content") or choice["message"].get("refusal") or ""
    return text, usage.get("prompt_tokens"), usage.get("completion_tokens"), choice.get("finish_reason") or ""


def _anthropic(model: Model, system: str, user: str) -> tuple[str, dict[str, Any]]:
    body: dict[str, Any] = {
        "model": model.model,
        "max_tokens": model.max_tokens,
        "messages": [{"role": "user", "content": user}],
    }
    return "/v1/messages", body | ({"system": system} if system else {})


def _read_anthropic(data: Any) -> tuple[str, Any, Any, str]:
    text = "".join(block["text"] for block in data["content"] if block.get("type") == "text")
    return text, data["usage"].get("input_tokens"), data["usage"].get("output_tokens"), data.get("stop_reason") or ""


def _gemini(model: Model, system: str, user: str) -> tuple[str, dict[str, Any]]:
    body: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {"maxOutputTokens": model.max_tokens},
    }
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    return f"/models/{quote(model.model, safe='')}:generateContent", body


def _read_gemini(data: Any) -> tuple[str, Any, Any, str]:
    if not data.get("candidates"):
        raise ProviderError(f"no answer: {(data.get('promptFeedback') or {}).get('blockReason', 'unknown reason')}")
    first, usage = data["candidates"][0], data.get("usageMetadata") or {}
    parts = (first.get("content") or {}).get("parts") or []
    text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
    output = usage.get("candidatesTokenCount")
    if output is not None:
        output += usage.get("thoughtsTokenCount") or 0  # Billed as output.
    return text, usage.get("promptTokenCount"), output, first.get("finishReason") or ""


def _ollama(model: Model, system: str, user: str) -> tuple[str, dict[str, Any]]:
    messages = [{"role": "system", "content": system}] if system else []
    options = {"num_predict": model.max_tokens}
    return "/api/chat", {
        "model": model.model, "messages": [*messages, {"role": "user", "content": user}], "stream": False, "options": options,
    }  # fmt: skip


def _read_ollama(data: Any) -> tuple[str, Any, Any, str]:
    return data["message"]["content"], data.get("prompt_eval_count"), data.get("eval_count"), data.get("done_reason") or ""


_Build = Callable[[Model, str, str], tuple[str, dict[str, Any]]]
_Read = Callable[[Any], tuple[str, Any, Any, str]]
_ADAPTERS: dict[str, tuple[_Build, _Read]] = {
    "openai": (_openai, _read_openai),
    "anthropic": (_anthropic, _read_anthropic),
    "gemini": (_gemini, _read_gemini),
    "ollama": (_ollama, _read_ollama),
}


def _is_local(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _headers(model: Model, key: str) -> dict[str, str]:
    if model.provider == "anthropic":
        return {"x-api-key": key, "anthropic-version": "2026-10-21"}
    if model.provider == "gemini":
        return {"x-goog-api-key": key}
    return {"authorization": f"Bearer {key}"} if key else {}


class HttpProvider:
    def __init__(self, model: Model, *, attempts: int = 4, transport: httpx.BaseTransport | None = None) -> None:
        default_url, default_key = _DEFAULTS[model.provider]
        base = (model.base_url or default_url).rstrip("/")
        parts = urlsplit(base)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.query:
            raise PromptBenchError(f"models.{model.name}: base_url is not a plain http(s) address")
        if parts.scheme == "http" and not _is_local(parts.hostname):
            raise PromptBenchError(f"models.{model.name}: plain http is allowed only for this computer; use https")
        # A key for the official service is never sent to another address by accident.
        variable = model.key_env or (default_key if not model.base_url or base == default_url else "")
        self._key = os.environ.get(variable, "") if variable else ""
        if variable and not self._key:
            raise PromptBenchError(f"models.{model.name}: set the environment variable {variable}")
        self._model = Model(**{**model.__dict__, "base_url": base})
        self._attempts = attempts
        self._client = httpx.Client(
            timeout=model.timeout, headers=_headers(model, self._key), follow_redirects=False, transport=transport
        )

    def close(self) -> None:
        self._client.close()

    def _redact(self, text: str) -> str:
        return text.replace(self._key, "[key]") if self._key else text

    def ask(self, case_id: str, system: str, user: str) -> Answer:
        build, read = _ADAPTERS[self._model.provider]
        path, body = build(self._model, system, user)
        if self._model.temperature is not None:
            target = {"gemini": "generationConfig", "ollama": "options"}.get(self._model.provider)
            (body[target] if target else body)["temperature"] = self._model.temperature
        for attempt in range(1, self._attempts + 1):
            start = time.perf_counter()
            try:
                response = self._client.post(self._model.base_url + path, json=body)
            except httpx.HTTPError as error:
                problem, wait = f"{type(error).__name__}: {error}", None
            else:
                latency = (time.perf_counter() - start) * 1000
                if response.status_code == 200:
                    return self._answer(read, response, latency)
                problem, wait = f"HTTP {response.status_code}: {response.text[:200]}", _retry_after(response)
                if response.status_code not in RETRY:
                    break
            if attempt < self._attempts:
                time.sleep(wait if wait is not None else min(8.0, 0.5 * 2**attempt) * random.uniform(0.5, 1))
        raise ProviderError(self._redact(problem))

    def _answer(self, read: _Read, response: httpx.Response, latency: float) -> Answer:
        try:
            text, sent, received, finish = read(response.json())
        except (KeyError, IndexError, TypeError, AttributeError, ValueError) as error:
            raise ProviderError(f"unexpected response ({type(error).__name__})") from None
        return Answer(str(text), latency, _count(sent), _count(received), str(finish))


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return min(30.0, max(0.0, float(response.headers["retry-after"])))
    except (KeyError, ValueError):
        return None


class ReplayProvider:
    """Answers recorded in a JSON Lines file, for testing checks without a model or a network."""

    def __init__(self, path: Path) -> None:
        self._answers: dict[str, dict[str, Any]] = {}
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    self._answers[str(row["id"])] = row
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise PromptBenchError(f"cannot read recorded answers from {path.name}: {type(error).__name__}") from None

    def ask(self, case_id: str, system: str, user: str) -> Answer:
        if case_id not in self._answers:
            raise ProviderError("no recorded answer for this case")
        row = self._answers[case_id]
        return Answer(str(row["output"]), 0.0, _count(row.get("input_tokens")), _count(row.get("output_tokens")), "replay")

    def close(self) -> None:
        pass


Provider = HttpProvider | ReplayProvider
