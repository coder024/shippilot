"""Central configuration. Every setting can be overridden with an env var (prefix SHIPPILOT_)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SHIPPILOT_", env_file=".env", extra="ignore")

    env: Literal["dev", "test", "prod"] = "dev"
    database_url: str = f"sqlite:///{BACKEND_DIR / 'shippilot.db'}"
    # In AWS the password is injected from Secrets Manager; database_url then contains "{password}".
    db_password: str | None = None

    # Single-service hosting: serve the built React app from the API. Unset when nginx or Vite serves it.
    static_dir: Path | None = None

    # Auth
    jwt_secret: str = "dev-only-secret-change-me-in-production-0123456789"
    jwt_ttl_minutes: int = 60 * 8
    github_webhook_secret: str = "dev-webhook-secret"

    # Context engine
    vector_store: Literal["memory", "hnsw", "pgvector"] = "memory"
    # vector_store=hnsw: below this many chunks per team, an exact numpy scan is faster (see docs/DSA.md).
    hnsw_exact_below: int = 20_000
    embedding_cache_size: int = 2_000
    embedding_cache_ttl_seconds: int = 3_600
    embedder: Literal["hashing", "openai"] = "hashing"
    embedding_dim: int = 384
    openai_api_key: str | None = None
    openai_embedding_model: str = "text-embedding-3-small"

    # LLM used by agents. "rule_based" is a deterministic offline baseline so the whole
    # platform (and CI) runs with no API key. Switch to "anthropic" or "openai" for real runs.
    llm_provider: Literal["rule_based", "anthropic", "openai"] = "rule_based"
    llm_model: str = "claude-sonnet-5-5"
    anthropic_api_key: str | None = None
    openai_chat_model: str = "gpt-4.1-mini"

    # Integrations: "fixtures" reads demo_data/, "github" calls the real GitHub REST API.
    integrations_backend: Literal["fixtures", "github"] = "fixtures"
    github_token: str | None = None
    github_repo: str | None = None  # "owner/name"
    demo_data_dir: Path = BACKEND_DIR / "demo_data"

    # Queue
    queue_backend: Literal["inline", "redis"] = "inline"
    redis_url: str = "redis://localhost:6379/0"

    # Rate limits: (burst, sustained requests per second), per user and per API process
    rate_limit_runs: tuple[int, float] = (20, 0.5)
    rate_limit_search: tuple[int, float] = (60, 10.0)
    rate_limit_login: tuple[int, float] = (10, 0.2)

    # Guardrails
    agent_max_steps: int = 12
    agent_max_cost_usd: float = 0.50

    # Observability
    otel_enabled: bool = False
    otel_endpoint: str = "http://localhost:4317"

    def check_production_safety(self) -> None:
        if self.env == "prod" and ("dev-only" in self.jwt_secret or self.github_webhook_secret.startswith("dev-")):
            raise RuntimeError(
                "Refusing to start in prod with default secrets: set SHIPPILOT_JWT_SECRET and "
                "SHIPPILOT_GITHUB_WEBHOOK_SECRET"
            )


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.check_production_safety()
    return s
