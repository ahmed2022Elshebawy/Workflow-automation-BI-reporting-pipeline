"""Triage orchestration: LLM → strict validation → one repair retry → rules fallback.

Ingestion must never fail because of the LLM. Every attempt is recorded (provider, model,
latency, tokens, outcome) so it can be written to `llm_calls` once the ticket id exists.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from typing import Any

from app.llm.base import CallMeta, LLMClient, LLMError, LLMTimeoutError, LLMValidationError, StructuredRequest
from app.llm.prompts import (
    TRIAGE_PROMPT_VERSION,
    TRIAGE_TOOL_DESCRIPTION,
    TRIAGE_TOOL_NAME,
    TicketContext,
    repair_suffix,
    triage_system_prompt,
    triage_user_message,
)
from app.logging_config import get_logger
from app.schemas.enums import TriageSource
from app.schemas.triage import TriageResult
from app.services.rules_classifier import RulesClassifier

log = get_logger("triage")

MAX_ATTEMPTS = 2  # first call + one repair retry


@dataclass
class AttemptRecord:
    provider: str
    model: str
    prompt_version: str
    attempt: int
    status: str  # success | validation_error | api_error | timeout
    latency_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    response: dict[str, Any] | None = None
    error: str | None = None

    @classmethod
    def from_meta(
        cls, client: LLMClient, attempt: int, status: str, meta: CallMeta, **kw: Any
    ) -> AttemptRecord:
        return cls(
            provider=client.provider,
            model=meta.model or client.model,
            prompt_version=TRIAGE_PROMPT_VERSION,
            attempt=attempt,
            status=status,
            latency_ms=meta.latency_ms,
            input_tokens=meta.input_tokens,
            output_tokens=meta.output_tokens,
            **kw,
        )


@dataclass
class TriageOutcome:
    result: TriageResult
    source: TriageSource
    attempts: list[AttemptRecord] = field(default_factory=list)
    fallback_reason: str | None = None

    @property
    def requires_human_review(self) -> bool:
        return self.result.requires_human_review


class TriageService:
    def __init__(
        self, client: LLMClient, rules: RulesClassifier | None = None, *, hard_timeout_s: float = 90
    ) -> None:
        self.client = client
        self.rules = rules or RulesClassifier()
        self.hard_timeout_s = hard_timeout_s

    def build_request(self, ctx: TicketContext) -> StructuredRequest:
        return StructuredRequest(
            system=triage_system_prompt(),
            user=triage_user_message(ctx),
            tool_name=TRIAGE_TOOL_NAME,
            tool_description=TRIAGE_TOOL_DESCRIPTION,
            max_tokens=1500,
            temperature=0.0,
            metadata={"ticket_context": ctx},
        )

    async def triage(self, ctx: TicketContext) -> TriageOutcome:
        request = self.build_request(ctx)
        attempts: list[AttemptRecord] = []
        reason: str

        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                res = await asyncio.wait_for(
                    self.client.structured_call(request, TriageResult), timeout=self.hard_timeout_s
                )
            except LLMValidationError as exc:
                attempts.append(
                    AttemptRecord.from_meta(
                        self.client,
                        attempt,
                        exc.status,
                        exc.meta,
                        response=exc.raw if isinstance(exc.raw, dict) else None,
                        error=_errors_text(exc.errors),
                    )
                )
                log.warning("triage.validation_failed", attempt=attempt, errors=exc.errors[:5])
                if attempt < MAX_ATTEMPTS:
                    request = replace(request, user=request.user + repair_suffix(exc.raw, exc.errors))
                    continue
                reason = "validation_failed_after_repair"
                break
            except (TimeoutError, LLMTimeoutError) as exc:
                meta = (
                    exc.meta
                    if isinstance(exc, LLMError)
                    else CallMeta(latency_ms=int(self.hard_timeout_s * 1000))
                )
                attempts.append(
                    AttemptRecord.from_meta(self.client, attempt, "timeout", meta, error=str(exc)[:500])
                )
                log.warning("triage.timeout", attempt=attempt)
                reason = "llm_timeout"
                break
            except LLMError as exc:
                attempts.append(
                    AttemptRecord.from_meta(self.client, attempt, exc.status, exc.meta, error=str(exc)[:500])
                )
                log.warning("triage.llm_error", attempt=attempt, error=str(exc)[:200])
                reason = "llm_api_error"
                break
            except Exception as exc:  # noqa: BLE001 - never let an unexpected provider bug fail ingestion
                attempts.append(
                    AttemptRecord.from_meta(
                        self.client,
                        attempt,
                        "api_error",
                        CallMeta(),
                        error=f"{type(exc).__name__}: {exc}"[:500],
                    )
                )
                log.exception("triage.unexpected_error", attempt=attempt)
                reason = "unexpected_error"
                break
            else:
                attempts.append(
                    AttemptRecord.from_meta(self.client, attempt, "success", res.meta, response=res.raw)
                )
                source = TriageSource.MOCK if self.client.provider == "mock" else TriageSource.LLM
                log.info(
                    "triage.success",
                    source=source.value,
                    attempt=attempt,
                    latency_ms=res.meta.latency_ms,
                    category=res.parsed.category.value,
                    priority=res.parsed.priority.value,
                )
                return TriageOutcome(result=res.parsed, source=source, attempts=attempts)

        return self._fallback(ctx, attempts, reason)

    def _fallback(self, ctx: TicketContext, attempts: list[AttemptRecord], reason: str) -> TriageOutcome:
        try:
            result = self.rules.classify(ctx)
        except Exception:  # noqa: BLE001 - the safety net itself must never fail ingestion
            log.exception("triage.rules_failed")
            result = minimal_triage(ctx)
        note = f" Fallback triage ({reason}); needs human review."
        result = result.model_copy(
            update={
                "requires_human_review": True,
                "priority_rationale": (result.priority_rationale + note)[:300],
            }
        )
        log.warning(
            "triage.fallback", reason=reason, category=result.category.value, priority=result.priority.value
        )
        return TriageOutcome(
            result=result, source=TriageSource.RULES_FALLBACK, attempts=attempts, fallback_reason=reason
        )


def minimal_triage(ctx: TicketContext) -> TriageResult:
    """Last-resort classification that always validates: General / Medium / human review."""
    from app.services.rules_classifier import detect_language

    ar = detect_language(ctx.text).value == "ar"
    return TriageResult.model_validate(
        {
            "detected_language": "ar" if ar else "en",
            "category": "General",
            "priority": "Medium",
            "priority_rationale": "Automatic triage unavailable; default priority pending human review.",
            "sentiment": "Neutral",
            "issue_tag": "general_inquiry",
            "short_summary": f"Unclassified ticket received via {ctx.channel}; manual triage required.",
            "short_summary_localized": "تذكرة غير مصنفة تحتاج إلى مراجعة يدوية."
            if ar
            else f"Unclassified ticket received via {ctx.channel}; manual triage required.",
            "recommended_department": "CUSTOMER_CARE",
            "suggested_action": "Read the ticket and triage it manually.",
            "suggested_reply": "شكراً لتواصلك معنا. سيقوم أحد أعضاء فريقنا بمراجعة رسالتك والرد عليك قريباً."
            if ar
            else "Thank you for contacting us. Our team will review your message and reply shortly.",
            "entities": {},
            "confidence": "low",
            "requires_human_review": True,
        }
    )


def _errors_text(errors: list[dict[str, Any]]) -> str:
    return "; ".join(f"{e.get('loc') or '(root)'}: {e.get('msg')}" for e in errors[:10])[:1000]
