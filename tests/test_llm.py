import json

import httpx
import pytest

from agentops.config import Settings
from agentops.llm import GeminiLLM, LLMError, Message, MockLLM, OllamaLLM, OpenAICompatLLM, build_llm, parse_json


def test_parse_json_variants() -> None:
    assert parse_json('{"a": 1}') == {"a": 1}
    assert parse_json('Sure:\n```json\n{"a": 2}\n```') == {"a": 2}
    assert parse_json('Plan follows {"a": 3} done') == {"a": 3}
    with pytest.raises(LLMError):
        parse_json("no json here")


def test_mock_requires_handler() -> None:
    with pytest.raises(LLMError):
        MockLLM().complete([Message("user", "hi")], task="plan")


def _client(handler) -> httpx.Client:  # type: ignore[no-untyped-def]
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_ollama_payload() -> None:
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(json.loads(req.content))
        return httpx.Response(200, json={"message": {"content": "{}"}, "prompt_eval_count": 7, "eval_count": 2})

    llm = OllamaLLM("http://x", "m", client=_client(handler))
    out = llm.complete([Message("user", "hi")], task="plan", json_mode=True)
    assert seen["format"] == "json" and seen["options"]["temperature"] == 0
    assert out.usage.prompt_tokens == 7


def test_openai_compat_auth_header() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["authorization"] == "Bearer k"
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {}})

    llm = OpenAICompatLLM("http://x/v1", "k", "m", client=_client(handler))
    assert llm.complete([Message("user", "hi")], task="t").text == "ok"


def test_gemini_moves_system_prompt() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        assert body["systemInstruction"]["parts"][0]["text"] == "sys"
        assert [c["role"] for c in body["contents"]] == ["user"]
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})

    llm = GeminiLLM("k", "m", client=_client(handler))
    assert llm.complete([Message("system", "sys"), Message("user", "hi")], task="t").text == "ok"


def test_http_errors_wrapped() -> None:
    llm = OllamaLLM("http://x", "m", client=_client(lambda r: httpx.Response(500)))
    with pytest.raises(LLMError):
        llm.complete([Message("user", "hi")], task="t")


def test_build_requires_keys() -> None:
    with pytest.raises(LLMError):
        build_llm(Settings(llm_provider="groq"))
    assert isinstance(build_llm(Settings(llm_provider="mock")), MockLLM)
