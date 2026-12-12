import pytest

from agentops.config import Settings


def test_defaults_run_offline() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.llm_provider == "mock"
    assert s.default_model() == "mock"


def test_env_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTOPS_LLM_PROVIDER", "groq")
    monkeypatch.setenv("AGENTOPS_LLM_MODEL", "llama-3.3-70b-versatile")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.llm_provider == "groq"
    assert s.default_model() == "llama-3.3-70b-versatile"


@pytest.mark.parametrize(("provider", "model"), [("ollama", "qwen2.5:3b-instruct"), ("gemini", "gemini-2.0-flash")])
def test_provider_default_models(provider: str, model: str) -> None:
    assert Settings(llm_provider=provider, _env_file=None).default_model() == model  # type: ignore[arg-type, call-arg]


def test_bad_provider_rejected() -> None:
    with pytest.raises(ValueError, match="llm_provider"):
        Settings(llm_provider="openai", _env_file=None)  # type: ignore[arg-type, call-arg]
