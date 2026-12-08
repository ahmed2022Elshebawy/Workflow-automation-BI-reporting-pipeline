"""Application settings, loaded from environment variables / .env."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Application
    app_env: Literal["development", "production", "test"] = "development"
    log_level: str = "INFO"
    log_format: Literal["json", "console"] = "json"
    api_key: SecretStr | None = None

    # Database
    postgres_user: str = "opsintel"
    postgres_password: SecretStr = SecretStr("opsintel_dev_password")
    postgres_db: str = "opsintel"
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    database_url_override: str | None = Field(default=None, alias="DATABASE_URL")
    db_pool_size: int = 5
    db_max_overflow: int = 10

    # LLM
    # anthropic | openai | mock. A provider without a key falls back to the other configured provider,
    # then to the offline mock — so pasting just one API key is enough.
    llm_provider: Literal["anthropic", "openai", "mock"] = "anthropic"
    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = "claude-sonnet-5-5"
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-5.4-mini"  # fast + cheap; reasoning models (gpt-5.5) can exceed the timeout
    openai_base_url: str | None = None
    llm_timeout_s: float = 60.0
    llm_max_retries: int = 2

    # Seeding
    seed_on_startup: bool = True
    seed_random_seed: int = 42

    # Alerts & scheduling
    alert_webhook_url: str | None = None
    alert_webhook_timeout_s: float = 5.0
    notification_max_attempts: int = 5
    report_tz: str = "Africa/Cairo"
    brief_cron: str = "0 8 * * mon"
    scheduler_enabled: bool = True
    brief_cache_ttl_minutes: int = 60
    # When the LLM brief still fails grounding after one repair: "fallback" stores the deterministic
    # template brief; "flag" stores the LLM brief with grounding_passed=false.
    brief_ungrounded_policy: Literal["fallback", "flag"] = "fallback"
    sla_sweep_interval_s: int = 300
    dispatch_interval_s: int = 30

    @computed_field  # type: ignore[prop-decorator]
    @property
    def database_url(self) -> str:
        if self.database_url_override:
            return self.database_url_override
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password.get_secret_value()}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    def _has_key(self, provider: str) -> bool:
        secret = self.anthropic_api_key if provider == "anthropic" else self.openai_api_key
        return bool(secret and secret.get_secret_value().strip())

    @property
    def effective_llm_provider(self) -> Literal["anthropic", "openai", "mock"]:
        """Requested provider if it has a key, else the other provider with a key, else the offline mock."""
        if self.llm_provider == "mock":
            return "mock"
        if self._has_key(self.llm_provider):
            return self.llm_provider
        other = "openai" if self.llm_provider == "anthropic" else "anthropic"
        return other if self._has_key(other) else "mock"  # type: ignore[return-value]


@lru_cache
def get_settings() -> Settings:
    return Settings()
