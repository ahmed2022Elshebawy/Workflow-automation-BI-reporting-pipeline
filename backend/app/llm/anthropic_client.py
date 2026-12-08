"""Anthropic Claude provider: forced tool use → strict Pydantic validation."""

from __future__ import annotations

import time
from typing import Any

import anthropic
import httpx

from app.llm.base import (
    CallMeta,
    LLMAPIError,
    LLMTimeoutError,
    LLMValidationError,
    StructuredRequest,
    StructuredResult,
    T,
    tool_input_schema,
    validate_payload,
)
from app.logging_config import get_logger

log = get_logger("llm.anthropic")


class AnthropicLLMClient:
    provider = "anthropic"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        timeout_s: float = 30.0,
        max_retries: int = 2,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.model = model
        # SDK-level retries cover 429/5xx/connection errors with exponential backoff.
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key, timeout=timeout_s, max_retries=max_retries, http_client=http_client
        )

    async def structured_call(self, request: StructuredRequest, schema: type[T]) -> StructuredResult[T]:
        tool = {
            "name": request.tool_name,
            "description": request.tool_description,
            "input_schema": tool_input_schema(schema),
        }
        started = time.monotonic()
        meta = CallMeta(model=self.model)
        try:
            response = await self._client.messages.create(
                model=self.model,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
                system=request.system,
                messages=[{"role": "user", "content": request.user}],
                tools=[tool],
                tool_choice={"type": "tool", "name": request.tool_name},
            )
        except anthropic.APITimeoutError as exc:
            meta.latency_ms = _elapsed_ms(started)
            raise LLMTimeoutError(f"Anthropic request timed out: {exc}", meta=meta) from exc
        except anthropic.APIStatusError as exc:
            meta.latency_ms = _elapsed_ms(started)
            raise LLMAPIError(f"Anthropic API error {exc.status_code}: {_short(exc)}", meta=meta) from exc
        except anthropic.APIError as exc:  # connection errors etc.
            meta.latency_ms = _elapsed_ms(started)
            raise LLMAPIError(f"Anthropic API error: {_short(exc)}", meta=meta) from exc

        meta.latency_ms = _elapsed_ms(started)
        meta.model = getattr(response, "model", self.model)
        meta.stop_reason = getattr(response, "stop_reason", None)
        if response.usage is not None:
            meta.input_tokens = response.usage.input_tokens
            meta.output_tokens = response.usage.output_tokens

        raw = _extract_tool_input(response.content, request.tool_name)
        if raw is None:
            raise LLMValidationError(
                f"Model did not call {request.tool_name} (stop_reason={meta.stop_reason})",
                raw=None,
                errors=[{"loc": "", "msg": f"expected a {request.tool_name} tool call", "type": "missing"}],
                meta=meta,
            )
        if meta.stop_reason == "max_tokens":
            log.warning("llm.truncated", tool=request.tool_name, output_tokens=meta.output_tokens)
        return validate_payload(schema, raw, meta)


def _extract_tool_input(content: list[Any], tool_name: str) -> dict[str, Any] | None:
    for block in content or []:
        if getattr(block, "type", None) == "tool_use" and getattr(block, "name", None) == tool_name:
            return dict(block.input) if isinstance(block.input, dict) else None
    return None


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _short(exc: Exception) -> str:
    return str(exc).replace("\n", " ")[:300]
