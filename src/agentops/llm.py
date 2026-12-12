"""Small provider layer: a deterministic mock, local Ollama, and two hosted APIs.

Every provider exposes the same ``complete`` call so agents never import a vendor SDK.
The hosted providers are optional and only used when their key is set.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from agentops.config import Settings


@dataclass(frozen=True)
class Message:
    role: str  # "system" | "user" | "assistant"
    content: str


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0


@dataclass
class Completion:
    text: str
    model: str
    usage: Usage = field(default_factory=Usage)


class LLM(Protocol):
    model: str

    def complete(self, messages: list[Message], *, task: str, json_mode: bool = False) -> Completion: ...


class LLMError(RuntimeError):
    pass


def _approx_tokens(text: str) -> int:
    return max(1, len(text) // 4)


Handler = Callable[[list[Message]], str]


class MockLLM:
    """Deterministic stand-in used in tests, CI and offline demos.

    Each agent registers a handler for its task name, so the mock runs the same
    graph as a real model with rule-based outputs.
    """

    def __init__(self, handlers: dict[str, Handler] | None = None) -> None:
        self.model = "mock"
        self.handlers: dict[str, Handler] = dict(handlers or {})

    def register(self, task: str, handler: Handler) -> None:
        self.handlers[task] = handler

    def complete(self, messages: list[Message], *, task: str, json_mode: bool = False) -> Completion:
        start = time.perf_counter()
        handler = self.handlers.get(task)
        if handler is None:
            raise LLMError(f"mock has no handler for task {task!r}")
        text = handler(messages)
        prompt = sum(_approx_tokens(m.content) for m in messages)
        return Completion(
            text=text,
            model=self.model,
            usage=Usage(prompt, _approx_tokens(text), (time.perf_counter() - start) * 1000),
        )


class _HTTPChatLLM:
    """Shared HTTP plumbing for chat-completion style endpoints."""

    def __init__(self, model: str, timeout_s: float, client: httpx.Client | None = None) -> None:
        self.model = model
        self._client = client or httpx.Client(timeout=timeout_s)

    def _post(self, url: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        try:
            resp = self._client.post(url, json=payload, headers=headers)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise LLMError(f"{type(self).__name__} request failed: {exc}") from exc
        data: dict[str, Any] = resp.json()
        return data


class OllamaLLM(_HTTPChatLLM):
    def __init__(self, base_url: str, model: str, timeout_s: float = 60.0, **kw: Any) -> None:
        super().__init__(model, timeout_s, **kw)
        self.base_url = base_url.rstrip("/")

    def complete(self, messages: list[Message], *, task: str, json_mode: bool = False) -> Completion:
        start = time.perf_counter()
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "stream": False,
            "options": {"temperature": 0},
        }
        if json_mode:
            payload["format"] = "json"
        data = self._post(f"{self.base_url}/api/chat", payload, {})
        return Completion(
            text=data["message"]["content"],
            model=self.model,
            usage=Usage(
                data.get("prompt_eval_count", 0),
                data.get("eval_count", 0),
                (time.perf_counter() - start) * 1000,
            ),
        )


class OpenAICompatLLM(_HTTPChatLLM):
    """Any OpenAI-compatible chat endpoint (used here for Groq)."""

    def __init__(self, base_url: str, api_key: str, model: str, timeout_s: float = 60.0, **kw: Any) -> None:
        super().__init__(model, timeout_s, **kw)
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

    def complete(self, messages: list[Message], *, task: str, json_mode: bool = False) -> Completion:
        start = time.perf_counter()
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "temperature": 0,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        data = self._post(
            f"{self.base_url}/chat/completions",
            payload,
            {"Authorization": f"Bearer {self.api_key}"},
        )
        usage = data.get("usage", {})
        return Completion(
            text=data["choices"][0]["message"]["content"],
            model=self.model,
            usage=Usage(
                usage.get("prompt_tokens", 0),
                usage.get("completion_tokens", 0),
                (time.perf_counter() - start) * 1000,
            ),
        )


class GeminiLLM(_HTTPChatLLM):
    BASE = "https://generativelanguage.googleapis.com/v1beta"

    def __init__(self, api_key: str, model: str, timeout_s: float = 60.0, **kw: Any) -> None:
        super().__init__(model, timeout_s, **kw)
        self.api_key = api_key

    def complete(self, messages: list[Message], *, task: str, json_mode: bool = False) -> Completion:
        start = time.perf_counter()
        system = "\n".join(m.content for m in messages if m.role == "system")
        contents = [
            {"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
            for m in messages
            if m.role != "system"
        ]
        payload: dict[str, Any] = {"contents": contents, "generationConfig": {"temperature": 0}}
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        if json_mode:
            payload["generationConfig"]["responseMimeType"] = "application/json"
        data = self._post(
            f"{self.BASE}/models/{self.model}:generateContent",
            payload,
            {"x-goog-api-key": self.api_key},
        )
        text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        meta = data.get("usageMetadata", {})
        return Completion(
            text=text,
            model=self.model,
            usage=Usage(
                meta.get("promptTokenCount", 0),
                meta.get("candidatesTokenCount", 0),
                (time.perf_counter() - start) * 1000,
            ),
        )


def build_llm(settings: Settings) -> LLM:
    model = settings.default_model()
    match settings.llm_provider:
        case "mock":
            return MockLLM()
        case "ollama":
            return OllamaLLM(settings.ollama_url, model, settings.llm_timeout_s)
        case "groq":
            if not settings.groq_api_key:
                raise LLMError("AGENTOPS_GROQ_API_KEY is not set")
            return OpenAICompatLLM(
                "https://api.groq.com/openai/v1",
                settings.groq_api_key,
                model,
                settings.llm_timeout_s,
            )
        case "gemini":
            if not settings.gemini_api_key:
                raise LLMError("AGENTOPS_GEMINI_API_KEY is not set")
            return GeminiLLM(settings.gemini_api_key, model, settings.llm_timeout_s)


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def parse_json(text: str) -> Any:
    """Parse model output that should be JSON, tolerating code fences and prose around it."""
    candidates = [text.strip()]
    candidates += [m.strip() for m in _FENCE.findall(text)]
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start, end = text.find(open_ch), text.rfind(close_ch)
        if 0 <= start < end:
            candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    raise LLMError(f"model did not return valid JSON: {text[:200]!r}")
