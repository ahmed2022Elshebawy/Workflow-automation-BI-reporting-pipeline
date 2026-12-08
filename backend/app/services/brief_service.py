"""Executive brief generation: SQL snapshot → LLM → schema → grounding → (repair) → persist.

Guarantees:
  * The LLM only sees the pre-computed metrics snapshot and never computes numbers.
  * Every stored LLM brief passed numeric + citation grounding, unless BRIEF_UNGROUNDED_POLICY=flag,
    in which case it is stored with grounding_passed=false.
  * LLM outages, two failed attempts, or offline mode produce a deterministic template brief
    (source='template_fallback'). Generation never fails because of the LLM.
  * Brief + LLM audit rows + 'brief_ready' outbox notification commit atomically.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.core.errors import UnprocessableError
from app.llm.base import CallMeta, LLMClient, LLMError, LLMTimeoutError, LLMValidationError, StructuredRequest
from app.llm.grounding import check_grounding
from app.llm.prompts import (
    BRIEF_PROMPT_VERSION,
    BRIEF_TOOL_DESCRIPTION,
    BRIEF_TOOL_NAME,
    brief_repair_suffix,
    brief_system_prompt,
    brief_user_message,
)
from app.logging_config import get_logger
from app.models import ExecutiveBriefRecord, LlmCall, Notification
from app.schemas.brief import ExecutiveBrief
from app.schemas.enums import NotificationStatus, NotificationTarget, NotificationType
from app.services.analytics_service import Window, metrics_snapshot, resolve_window
from app.services.brief_template import build_template_brief

log = get_logger("brief")

MAX_ATTEMPTS = 2  # first call + one repair retry
TEMPLATE_MODEL = "deterministic-template-v1"


@dataclass
class BriefAttempt:
    attempt: int
    status: str  # success | validation_error | api_error | timeout
    meta: CallMeta
    response: dict[str, Any] | None = None
    error: str | None = None


@dataclass
class BriefOutcome:
    record: ExecutiveBriefRecord
    cached: bool
    attempts: list[BriefAttempt] = field(default_factory=list)
    fallback_reason: str | None = None


class BriefService:
    def __init__(
        self, client: LLMClient, settings: Settings | None = None, *, hard_timeout_s: float = 120
    ) -> None:
        self.client = client
        self.settings = settings or get_settings()
        self.hard_timeout_s = hard_timeout_s

    # ── public ────────────────────────────────────────────────────────────
    async def generate(
        self,
        session: AsyncSession,
        *,
        as_of: datetime | None = None,
        window_days: int = 7,
        force_regenerate: bool = False,
        trigger: str = "manual",
    ) -> BriefOutcome:
        explicit_as_of = as_of is not None
        w = resolve_window(as_of, window_days)

        # 1) reads: cache lookup + metrics snapshot (short transaction)
        if not force_regenerate:
            cached = await self._cached(session, w, explicit_as_of)
            if cached is not None:  # no rollback here: it would expire the loaded record
                log.info("brief.cache_hit", brief_id=str(cached.id), window_days=window_days)
                return BriefOutcome(record=cached, cached=True)
        snapshot = await metrics_snapshot(session, w)
        await session.rollback()  # release the connection before the LLM call
        if not snapshot.get("top_issues"):
            # Nothing happened in either window: there is no story to tell and nothing to ground.
            raise UnprocessableError(
                "NO_DATA_IN_WINDOW",
                f"No tickets in the last {window_days * 2} days, so there is nothing to brief yet.",
            )

        # 2) LLM (no transaction held)
        brief, source, model, grounding_passed, issues, attempts, reason = await self._compose(snapshot)

        # 3) atomic write: brief + audit rows + outbox
        async with session.begin():
            record = ExecutiveBriefRecord(
                as_of=w.as_of,
                window_days=w.window_days,
                current_start=w.current_start,
                current_end=w.as_of,
                prior_start=w.prior_start,
                prior_end=w.current_start,
                metrics_snapshot=snapshot,
                brief=brief.model_dump(mode="json"),
                grounding_passed=grounding_passed,
                grounding_issues=issues,
                source=source,
                trigger=trigger,
                model=model,
            )
            session.add(record)
            await session.flush()
            session.add_all(self._audit_rows(record.id, attempts))
            session.add(self._ready_notification(record, brief))
            record_id = record.id

        record = (
            await session.execute(select(ExecutiveBriefRecord).where(ExecutiveBriefRecord.id == record_id))
        ).scalar_one()
        log.info(
            "brief.generated",
            brief_id=str(record_id),
            source=source,
            grounding_passed=grounding_passed,
            attempts=len(attempts),
            fallback_reason=reason,
            trigger=trigger,
        )
        return BriefOutcome(record=record, cached=False, attempts=attempts, fallback_reason=reason)

    # ── internals ─────────────────────────────────────────────────────────
    async def _cached(
        self, session: AsyncSession, w: Window, explicit_as_of: bool
    ) -> ExecutiveBriefRecord | None:
        cutoff = datetime.now(UTC) - timedelta(minutes=self.settings.brief_cache_ttl_minutes)
        stmt = (
            select(ExecutiveBriefRecord)
            .where(
                ExecutiveBriefRecord.window_days == w.window_days, ExecutiveBriefRecord.created_at >= cutoff
            )
            .order_by(ExecutiveBriefRecord.created_at.desc())
            .limit(1)
        )
        if explicit_as_of:
            stmt = stmt.where(ExecutiveBriefRecord.as_of == w.as_of)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def _compose(self, snapshot: dict[str, Any]):
        """Returns (brief, source, model, grounding_passed, issues, attempts, fallback_reason)."""
        if self.client.provider == "mock":
            return self._template(snapshot, [], "offline_mode")

        request = StructuredRequest(
            system=brief_system_prompt(),
            user=brief_user_message(snapshot),
            tool_name=BRIEF_TOOL_NAME,
            tool_description=BRIEF_TOOL_DESCRIPTION,
            max_tokens=3000,
            temperature=0.2,
        )
        attempts: list[BriefAttempt] = []
        last_ungrounded: tuple[ExecutiveBrief, list[dict[str, str]]] | None = None
        reason = "unknown"

        for n in range(1, MAX_ATTEMPTS + 1):
            try:
                res = await asyncio.wait_for(
                    self.client.structured_call(request, ExecutiveBrief), timeout=self.hard_timeout_s
                )
            except LLMValidationError as exc:
                attempts.append(
                    BriefAttempt(
                        n,
                        "validation_error",
                        exc.meta,
                        exc.raw if isinstance(exc.raw, dict) else None,
                        "schema: " + "; ".join(f"{e['loc']}: {e['msg']}" for e in exc.errors)[:1000],
                    )
                )
                problems, previous = [{**e, "type": "schema"} for e in exc.errors], exc.raw
                reason = "schema_invalid_after_repair"
            except (TimeoutError, LLMTimeoutError) as exc:
                meta = (
                    exc.meta
                    if isinstance(exc, LLMError)
                    else CallMeta(latency_ms=int(self.hard_timeout_s * 1000))
                )
                attempts.append(BriefAttempt(n, "timeout", meta, error=str(exc)[:500]))
                reason = "llm_timeout"
                break
            except LLMError as exc:
                attempts.append(BriefAttempt(n, exc.status, exc.meta, error=str(exc)[:500]))
                reason = "llm_api_error"
                break
            except Exception as exc:  # noqa: BLE001 - never fail brief generation on a provider bug
                log.exception("brief.unexpected_llm_error")
                attempts.append(
                    BriefAttempt(n, "api_error", CallMeta(), error=f"{type(exc).__name__}: {exc}"[:500])
                )
                reason = "unexpected_error"
                break
            else:
                grounding = check_grounding(res.parsed, snapshot)
                if grounding.passed:
                    attempts.append(BriefAttempt(n, "success", res.meta, res.raw))
                    return res.parsed, "llm", res.meta.model or self.client.model, True, [], attempts, None
                issues = grounding.as_dicts()
                attempts.append(
                    BriefAttempt(
                        n,
                        "validation_error",
                        res.meta,
                        res.raw,
                        "grounding: "
                        + "; ".join(f"{i['field']}={i['value']} ({i['type']})" for i in issues)[:1000],
                    )
                )
                log.warning("brief.ungrounded", attempt=n, issues=issues[:10])
                last_ungrounded = (res.parsed, issues)
                problems, previous = issues, res.raw
                reason = "ungrounded_after_repair"
            if n < MAX_ATTEMPTS:
                request = replace(request, user=request.user + brief_repair_suffix(previous, problems))

        if last_ungrounded and self.settings.brief_ungrounded_policy == "flag":
            brief, issues = last_ungrounded
            return brief, "llm", self.client.model, False, issues, attempts, reason
        return self._template(snapshot, attempts, reason)

    def _template(self, snapshot: dict[str, Any], attempts: list[BriefAttempt], reason: str):
        brief = build_template_brief(snapshot)
        grounding = check_grounding(brief, snapshot)  # defence in depth: the template must be grounded too
        if not grounding.passed:  # pragma: no cover - would indicate a template bug
            log.error("brief.template_ungrounded", issues=grounding.as_dicts())
        return (
            brief,
            "template_fallback",
            TEMPLATE_MODEL,
            grounding.passed,
            grounding.as_dicts(),
            attempts,
            reason,
        )

    def _audit_rows(self, brief_id: uuid.UUID, attempts: list[BriefAttempt]) -> list[LlmCall]:
        return [
            LlmCall(
                purpose="brief",
                brief_id=brief_id,
                provider=self.client.provider,
                model=(a.meta.model or self.client.model)[:64],
                prompt_version=BRIEF_PROMPT_VERSION,
                attempt=a.attempt,
                status=a.status,
                latency_ms=a.meta.latency_ms,
                input_tokens=a.meta.input_tokens,
                output_tokens=a.meta.output_tokens,
                response=a.response,
                error=a.error,
            )
            for a in attempts
        ]

    def _ready_notification(self, record: ExecutiveBriefRecord, brief: ExecutiveBrief) -> Notification:
        url = self.settings.alert_webhook_url
        return Notification(
            type=NotificationType.BRIEF_READY.value,
            brief_id=record.id,
            target=NotificationTarget.WEBHOOK.value if url else NotificationTarget.LOG.value,
            destination=url,
            status=NotificationStatus.PENDING.value,
            payload={
                "kind": NotificationType.BRIEF_READY.value,
                "brief_id": str(record.id),
                "headline": brief.headline,
                "overall_trend": brief.overall_trend.value,
                "source": record.source,
                "grounding_passed": record.grounding_passed,
                "window_days": record.window_days,
                "as_of": record.as_of.isoformat(),
                "trigger": record.trigger,
            },
        )


async def generate_scheduled_brief(client: LLMClient, session: AsyncSession) -> BriefOutcome:
    return await BriefService(client).generate(
        session, window_days=7, force_regenerate=True, trigger="scheduled"
    )


__all__ = ["BriefOutcome", "BriefService", "generate_scheduled_brief", "resolve_window"]
