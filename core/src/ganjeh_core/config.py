"""Runtime configuration, read from ``GANJEH_*`` environment variables (or ``.env``)."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from ganjeh_core.crypto import decode_master_key

DEFAULT_VECTOR_WEIGHT = 5.0
DEFAULT_VECTOR_MARGIN = 0.03


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GANJEH_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
    )

    # storage
    database_url: str = "postgresql+asyncpg://ganjeh:ganjeh@localhost:5432/ganjeh"
    redis_url: str = "redis://localhost:6379/0"
    master_key: SecretStr | None = Field(
        default=None, description="base64 of 32 random bytes; wraps every per-user data key"
    )

    client_access: bool = False
    web_access: bool = False
    browser_access: bool = False

    # messengers
    public_url: str | None = Field(default=None, description="https://host the webhooks live on")
    telegram_token: SecretStr | None = None
    telegram_webhook_secret: SecretStr | None = None
    telegram_api_base: str = "https://api.telegram.org"
    bale_token: SecretStr | None = None
    bale_webhook_secret: SecretStr | None = None
    bale_api_base: str = "https://tapi.bale.ai"

    # embeddings: local ONNX (fastembed), any OpenAI-compatible /embeddings, a
    # deterministic hash (tests) or none (keyword search only)
    embedding_provider: Literal["local", "openai", "hash", "none"] = "local"
    embedding_model: str = "intfloat/multilingual-e5-small"
    embedding_base_url: str | None = None
    embedding_api_key: SecretStr | None = None
    embedding_cache_dir: str | None = None
    # weight of the vector ranking in Reciprocal Rank Fusion (keyword = 1); see eval/README.md
    hybrid_vector_weight: float = DEFAULT_VECTOR_WEIGHT
    # drop vector hits more than this below the best similarity (None = keep all)
    vector_margin: float | None = DEFAULT_VECTOR_MARGIN
    # In hybrid search only, require this cosine when BM25 has no candidates.
    hybrid_fallback_min_cosine: float | None = Field(
        default=None, ge=-1.0, le=1.0, allow_inf_nan=False
    )

    # optional LLM for /ask, summaries and tags: any OpenAI-compatible endpoint
    # (Ollama, vLLM, llama.cpp, OpenRouter, ...) or none
    llm_provider: Literal["openai", "none"] = "none"
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: SecretStr | None = None
    llm_model: str = "qwen2.5:3b"
    llm_timeout_seconds: float = 60.0

    # optional speech-to-text: Sokhan or any OpenAI-compatible /audio/transcriptions
    stt_base_url: str | None = None
    stt_api_key: SecretStr | None = None
    stt_model: str = "sokhan"
    ocr_base_url: str | None = None

    # limits
    max_file_mb: int = 20
    max_link_mb: int = 3
    daily_quota_items: int | None = Field(default=None, ge=0)
    daily_quota_links: int | None = Field(default=None, ge=0)
    daily_quota_asks: int | None = Field(default=None, ge=0)

    log_level: str = "INFO"

    def require_master_key(self) -> bytes:
        if self.master_key is None:
            raise RuntimeError(
                "GANJEH_MASTER_KEY is not set; generate one with `ganjeh-worker keygen`"
            )
        return decode_master_key(self.master_key.get_secret_value())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
