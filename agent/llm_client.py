"""Role: Loads Groq configuration from `.env` and builds the deterministic ChatGroq LLM client."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values
from langchain_groq import ChatGroq

DEFAULT_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"


@dataclass(frozen=True)
class GroqConfig:
    """Validated Groq API settings loaded from `.env`."""

    api_key: str
    model: str = DEFAULT_GROQ_MODEL
    temperature: float = 0.0

    @classmethod
    def from_env(cls, env_path: Path = DEFAULT_ENV_PATH) -> GroqConfig:
        """Read and validate `GROQ_API_KEY` and optional `GROQ_MODEL` from `env_path`."""
        raw = dotenv_values(env_path) if env_path.exists() else {}
        api_key = (raw.get("GROQ_API_KEY") or os.environ.get("GROQ_API_KEY") or "").strip()
        if not api_key:
            raise ValueError(
                f"Missing required `GROQ_API_KEY` in {env_path.name}. "
                "Add your Groq API key to `.env` before running the live LLM agent."
            )
        model = (raw.get("GROQ_MODEL") or os.environ.get("GROQ_MODEL") or DEFAULT_GROQ_MODEL).strip()
        return cls(api_key=api_key, model=model or DEFAULT_GROQ_MODEL, temperature=0.0)


def get_chat_llm(config: GroqConfig | None = None) -> ChatGroq:
    """Instantiate a zero-temperature `ChatGroq` model for deterministic SQL generation."""
    cfg = config or GroqConfig.from_env()
    return ChatGroq(
        api_key=cfg.api_key,
        model=cfg.model,
        temperature=cfg.temperature,
        max_retries=4,
    )
