"""Runtime settings, read from environment variables (prefix AGENTOPS_)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

Provider = Literal["mock", "ollama", "groq", "gemini"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTOPS_", env_file=".env", extra="ignore")

    llm_provider: Provider = "mock"
    llm_model: str = ""
    llm_timeout_s: float = 60.0
    ollama_url: str = "http://localhost:11434"
    groq_api_key: str = ""
    gemini_api_key: str = ""

    database_url: str = "sqlite:///./data/agentops.db"
    checkpoint_path: Path = Path("./data/checkpoints.db")
    audit_path: Path = Path("./data/audit.jsonl")
    trace_path: Path = Path("./data/traces.jsonl")

    langfuse_host: str = ""
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""

    policy_path: Path = Path(__file__).parent / "policies" / "rules.json"
    http_tool_allowlist: list[str] = ["https://api.frankfurter.dev"]

    def default_model(self) -> str:
        if self.llm_model:
            return self.llm_model
        return {
            "mock": "mock",
            "ollama": "qwen2.5:3b-instruct",
            "groq": "llama-3.1-8b-instant",
            "gemini": "gemini-2.0-flash",
        }[self.llm_provider]


@lru_cache
def get_settings() -> Settings:
    return Settings()
