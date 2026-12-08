"""Build the configured LLM client (singleton per process)."""

from __future__ import annotations

from functools import lru_cache

from app.config import get_settings
from app.llm.base import LLMClient
from app.logging_config import get_logger

log = get_logger("llm")


@lru_cache
def get_llm_client() -> LLMClient:
    s = get_settings()
    if s.effective_llm_provider == "anthropic":
        from app.llm.anthropic_client import AnthropicLLMClient

        log.info("llm.provider", provider="anthropic", model=s.anthropic_model)
        return AnthropicLLMClient(
            api_key=s.anthropic_api_key.get_secret_value(),  # type: ignore[union-attr]
            model=s.anthropic_model,
            timeout_s=s.llm_timeout_s,
            max_retries=s.llm_max_retries,
        )
    if s.effective_llm_provider == "openai":
        from app.llm.openai_client import OpenAILLMClient

        log.info("llm.provider", provider="openai", model=s.openai_model)
        return OpenAILLMClient(
            api_key=s.openai_api_key.get_secret_value(),  # type: ignore[union-attr]
            model=s.openai_model,
            timeout_s=s.llm_timeout_s,
            max_retries=s.llm_max_retries,
            base_url=s.openai_base_url or None,
        )
    from app.llm.mock_client import MockLLMClient

    if s.llm_provider != "mock":
        log.warning("llm.provider", provider="mock", reason="no ANTHROPIC_API_KEY / OPENAI_API_KEY")
    else:
        log.info("llm.provider", provider="mock")
    return MockLLMClient()
