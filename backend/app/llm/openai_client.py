"""OpenAI provider: forced function call → strict Pydantic validation (same contract as Claude).

Uses Chat Completions with one function tool and a forced `tool_choice`, so the model must return
arguments for that function. Arguments are validated with the same Pydantic models as every other
provider, so the rest of the pipeline (repair loop, grounding, fallbacks, audit) is unchanged.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
import openai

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

log = get_logger("llm.openai")

# Reasoning-style model families accept only the default temperature.
_NO_TEMPERATURE_PREFIXES = ("o1", "o3", "o4", "gpt-5", "gpt-6")


class OpenAILLMClient:
    provider = "openai"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        timeout_s: float = 30.0,
        max_retries: int = 2,
        base_url: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.model = model
        self._send_temperature = not model.lower().startswith(_NO_TEMPERATURE_PREFIXES)
        # SDK-level retries cover 429/5xx/connection errors with exponential backoff.
        self._client = openai.AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout_s,
            max_retries=max_retries,
            http_client=http_client,
        )

    async def structured_call(self, request: StructuredRequest, schema: type[T]) -> StructuredResult[T]:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": request.tool_name,
                        "description": request.tool_description,
                        "parameters": tool_input_schema(schema),
                    },
                }
            ],
            "tool_choice": {"type": "function", "function": {"name": request.tool_name}},
            # Reasoning models also spend completion tokens thinking, so keep headroom.
            "max_completion_tokens": max(request.max_tokens, 4000),
        }
        if self._send_temperature:
            kwargs["temperature"] = request.temperature

        started = time.monotonic()
        meta = CallMeta(model=self.model)
        try:
            try:
                response = await self._client.chat.completions.create(**kwargs)
            except openai.BadRequestError as exc:
                # Some models reject a non-default temperature; retry once without it and remember.
                if "temperature" in kwargs and "temperature" in str(exc).lower():
                    log.info("llm.openai.temperature_unsupported", model=self.model)
                    self._send_temperature = False
                    kwargs.pop("temperature")
                    response = await self._client.chat.completions.create(**kwargs)
                else:
                    raise
        except openai.APITimeoutError as exc:
            meta.latency_ms = _elapsed_ms(started)
            raise LLMTimeoutError(f"OpenAI request timed out: {exc}", meta=meta) from exc
        except openai.APIStatusError as exc:
            meta.latency_ms = _elapsed_ms(started)
            hint = " (check OPENAI_MODEL)" if exc.status_code == 404 else ""
            raise LLMAPIError(f"OpenAI API error {exc.status_code}{hint}: {_short(exc)}", meta=meta) from exc
        except openai.APIError as exc:  # connection errors etc.
            meta.latency_ms = _elapsed_ms(started)
            raise LLMAPIError(f"OpenAI API error: {_short(exc)}", meta=meta) from exc

        meta.latency_ms = _elapsed_ms(started)
        meta.model = getattr(response, "model", None) or self.model
        choice = response.choices[0] if response.choices else None
        meta.stop_reason = getattr(choice, "finish_reason", None)
        if response.usage is not None:
            meta.input_tokens = response.usage.prompt_tokens
            meta.output_tokens = response.usage.completion_tokens

        raw = _extract_arguments(choice, request.tool_name)
        if raw is None:
            raise LLMValidationError(
                f"Model did not call {request.tool_name} with valid JSON (finish_reason={meta.stop_reason})",
                raw=None,
                errors=[
                    {
                        "loc": "",
                        "msg": f"expected {request.tool_name} arguments as a JSON object",
                        "type": "missing",
                    }
                ],
                meta=meta,
            )
        if meta.stop_reason == "length":
            log.warning("llm.truncated", tool=request.tool_name, output_tokens=meta.output_tokens)
        return validate_payload(schema, raw, meta)


def _extract_arguments(choice: Any, tool_name: str) -> dict[str, Any] | None:
    message = getattr(choice, "message", None)
    for call in getattr(message, "tool_calls", None) or []:
        fn = getattr(call, "function", None)
        if fn is not None and fn.name == tool_name:
            try:
                parsed = json.loads(fn.arguments or "")
            except json.JSONDecodeError:
                return None
            return parsed if isinstance(parsed, dict) else None
    return None


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _short(exc: Exception) -> str:
    return str(exc).replace("\n", " ")[:300]
