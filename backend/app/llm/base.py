"""Provider-agnostic structured-output contract for LLM calls.

Every provider must return a Pydantic-validated object or raise one of the typed errors
below. Callers (services) own retry/repair/fallback policy and the audit log.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Generic, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


# ───────────────────────────── errors ─────────────────────────────
class LLMError(Exception):
    """Base class. `meta` carries whatever usage/latency is known for the audit log."""

    status = "api_error"

    def __init__(self, message: str, *, meta: CallMeta | None = None) -> None:
        super().__init__(message)
        self.meta = meta or CallMeta()


class LLMTimeoutError(LLMError):
    status = "timeout"


class LLMAPIError(LLMError):
    status = "api_error"


class LLMValidationError(LLMError):
    """Model answered, but the payload violated the schema."""

    status = "validation_error"

    def __init__(
        self, message: str, *, raw: Any, errors: list[dict[str, Any]], meta: CallMeta | None = None
    ) -> None:
        super().__init__(message, meta=meta)
        self.raw = raw
        self.errors = errors


# ───────────────────────────── request/response ─────────────────────────────
@dataclass
class CallMeta:
    model: str | None = None
    latency_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    stop_reason: str | None = None


@dataclass
class StructuredRequest:
    system: str
    user: str
    tool_name: str
    tool_description: str
    max_tokens: int = 1500
    temperature: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class StructuredResult(Generic[T]):
    parsed: T
    raw: dict[str, Any]
    meta: CallMeta


@runtime_checkable
class LLMClient(Protocol):
    provider: str
    model: str

    async def structured_call(self, request: StructuredRequest, schema: type[T]) -> StructuredResult[T]:
        """Return an instance of `schema` or raise LLMValidationError / LLMTimeoutError / LLMAPIError."""
        ...


# ───────────────────────────── helpers ─────────────────────────────
def validate_payload(schema: type[T], raw: Any, meta: CallMeta) -> StructuredResult[T]:
    """Strict Pydantic validation shared by all providers."""
    try:
        parsed = schema.model_validate(raw)
    except ValidationError as exc:
        errors = [
            {"loc": ".".join(str(p) for p in e["loc"]), "msg": e["msg"], "type": e["type"]}
            for e in exc.errors(include_url=False, include_context=False)
        ]
        raise LLMValidationError(
            f"{schema.__name__} validation failed ({len(errors)} error(s))", raw=raw, errors=errors, meta=meta
        ) from exc
    return StructuredResult(parsed=parsed, raw=raw if isinstance(raw, dict) else {}, meta=meta)


def tool_input_schema(schema: type[BaseModel]) -> dict[str, Any]:
    """JSON Schema for a tool's input with all $refs inlined (no $defs), for maximum provider compat."""
    full = schema.model_json_schema()
    defs = full.pop("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                target = defs[node["$ref"].split("/")[-1]]
                merged = {**copy.deepcopy(target), **{k: v for k, v in node.items() if k != "$ref"}}
                return resolve(merged)
            return {k: resolve(v) for k, v in node.items() if not (k == "title" and isinstance(v, str))}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return resolve(full)
