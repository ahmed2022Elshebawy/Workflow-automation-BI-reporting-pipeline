"""Ticket use-cases: ingest, read, status lifecycle, re-triage.

Transaction discipline for ingest/retriage: reads happen first, the read transaction is closed,
the (slow) LLM call runs with NO database transaction open, then all writes — ticket, events,
LLM audit rows and outbox alerts — commit atomically.
"""

from __future__ import annotations

import base64
import binascii
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Select, and_, or_, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, NotFoundError, UnprocessableError
from app.llm.prompts import TicketContext
from app.logging_config import get_logger
from app.models import Branch, LlmCall, SlaPolicy, Ticket, TicketEvent
from app.schemas.enums import (
    OPEN_STATUSES,
    NotificationType,
    Priority,
    TicketEventType,
    TicketStatus,
)
from app.schemas.tickets_api import (
    BranchOut,
    CustomerOut,
    EscalationOut,
    IngestRequest,
    LlmAttemptOut,
    SlaOut,
    StatusUpdate,
    TicketDetail,
    TicketEventOut,
    TicketOut,
    TicketSummary,
    TriageOut,
)
from app.services.customer_service import find_customer, upsert_customer
from app.services.escalation_service import queue_ticket_alert
from app.services.sla_service import record_breach, sla_terms
from app.services.triage_service import AttemptRecord, TriageOutcome, TriageService

log = get_logger("tickets")

MAX_FUTURE_SKEW = timedelta(minutes=5)
MAX_BACKFILL = timedelta(days=30)

# Lifecycle state machine
ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    TicketStatus.OPEN.value: {TicketStatus.IN_PROGRESS.value, TicketStatus.RESOLVED.value},
    TicketStatus.IN_PROGRESS.value: {TicketStatus.OPEN.value, TicketStatus.RESOLVED.value},
    TicketStatus.RESOLVED.value: {TicketStatus.CLOSED.value, TicketStatus.IN_PROGRESS.value},  # reopen
    TicketStatus.CLOSED.value: set(),
}

TRIAGE_FIELDS = (
    "category",
    "priority",
    "sentiment",
    "issue_tag",
    "department_code",
    "language",
    "requires_human_review",
    "triage_source",
)


@dataclass
class IngestResult:
    ticket: Ticket
    escalation: EscalationOut
    outcome: TriageOutcome


@dataclass
class RetriageResult:
    ticket: Ticket
    changes: dict[str, dict[str, Any]]
    escalation: EscalationOut


# ───────────────────────────── lookups ─────────────────────────────
def _parse_ident(ident: str) -> tuple[str, Any]:
    try:
        return "id", uuid.UUID(ident)
    except ValueError:
        return "number", ident.strip().upper()


async def load_ticket(session: AsyncSession, ident: str, *, for_update: bool = False) -> Ticket:
    """Load by UUID or ticket number (e.g. TKT-001042)."""
    kind, value = _parse_ident(ident)
    stmt = select(Ticket).where(Ticket.id == value if kind == "id" else Ticket.ticket_number == value)
    if for_update:
        stmt = stmt.with_for_update(of=Ticket)
    stmt = stmt.execution_options(populate_existing=True)
    ticket = (await session.execute(stmt)).unique().scalar_one_or_none()
    if ticket is None:
        raise NotFoundError("Ticket", ident)
    return ticket


async def policy_hours(session: AsyncSession) -> dict[str, int]:
    rows = (await session.execute(select(SlaPolicy.priority, SlaPolicy.resolution_hours))).all()
    return {p: h for p, h in rows}


async def _resolve_branch(session: AsyncSession, code: str | None) -> Branch | None:
    if not code:
        return None
    branch = (await session.execute(select(Branch).where(Branch.code == code))).scalar_one_or_none()
    if branch is None or not branch.is_active:
        codes = (
            await session.execute(select(Branch.code).where(Branch.is_active).order_by(Branch.code))
        ).scalars()
        raise UnprocessableError(
            "UNKNOWN_BRANCH", f"Unknown or inactive branch_code {code!r}", {"valid_branch_codes": list(codes)}
        )
    return branch


async def _idempotency_conflict(session: AsyncSession, key: str) -> None:
    row = (
        await session.execute(select(Ticket.id, Ticket.ticket_number).where(Ticket.idempotency_key == key))
    ).first()
    if row:
        raise ConflictError(
            "IDEMPOTENCY_CONFLICT",
            "A ticket with this Idempotency-Key already exists",
            {"existing_ticket_id": str(row.id), "ticket_number": row.ticket_number, "idempotency_key": key},
        )


def _ticket_context(
    text: str, channel: str, received_at: datetime, branch: Branch | None, customer_name: str | None
) -> TicketContext:
    return TicketContext(
        text=text,
        channel=channel,
        received_at=received_at,
        branch_code=branch.code if branch else None,
        branch_name=branch.name if branch else None,
        branch_city=branch.city if branch else None,
        branch_country=branch.country_code if branch else None,
        branch_currency=branch.currency if branch else None,
        customer_name=customer_name,
    )


def _llm_rows(ticket_id: uuid.UUID, attempts: list[AttemptRecord]) -> list[LlmCall]:
    return [
        LlmCall(
            purpose="triage",
            ticket_id=ticket_id,
            provider=a.provider,
            model=a.model[:64],
            prompt_version=a.prompt_version,
            attempt=a.attempt,
            status=a.status,
            latency_ms=a.latency_ms,
            input_tokens=a.input_tokens,
            output_tokens=a.output_tokens,
            response=a.response,
            error=a.error,
        )
        for a in attempts
    ]


def _apply_triage(ticket: Ticket, outcome: TriageOutcome) -> None:
    r = outcome.result
    ticket.language = r.detected_language.value
    ticket.category = r.category.value
    ticket.priority = r.priority.value
    ticket.sentiment = r.sentiment.value
    ticket.issue_tag = r.issue_tag
    ticket.department_code = r.recommended_department.value
    ticket.short_summary_en = r.short_summary
    ticket.short_summary_localized = r.short_summary_localized
    ticket.suggested_action = r.suggested_action
    ticket.suggested_reply = r.suggested_reply
    ticket.entities = {**r.entities.model_dump(), "_priority_rationale": r.priority_rationale}
    ticket.triage_confidence = r.confidence.value
    ticket.requires_human_review = outcome.requires_human_review
    ticket.triage_source = outcome.source.value


def _triage_note(outcome: TriageOutcome) -> str:
    r = outcome.result
    note = f"{r.category.value} / {r.priority.value} / {r.issue_tag} via {outcome.source.value}"
    if outcome.fallback_reason:
        note += f" (fallback: {outcome.fallback_reason})"
    return note


# ───────────────────────────── ingest ─────────────────────────────
async def ingest_ticket(
    session: AsyncSession, payload: IngestRequest, triage: TriageService, idempotency_key: str | None
) -> IngestResult:
    now = datetime.now(UTC)
    created_at = payload.received_at or now
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    created_at = created_at.astimezone(UTC)
    if created_at > now + MAX_FUTURE_SKEW:
        raise UnprocessableError("INVALID_RECEIVED_AT", "received_at is in the future")
    if created_at < now - MAX_BACKFILL:
        raise UnprocessableError("INVALID_RECEIVED_AT", f"received_at is older than {MAX_BACKFILL.days} days")

    # 1) Reads (short transaction)
    if idempotency_key:
        await _idempotency_conflict(session, idempotency_key)
    branch = await _resolve_branch(session, payload.branch_code)
    customer_name = payload.customer.name if payload.customer else None
    if payload.customer and not customer_name:
        known = await find_customer(session, payload.customer)
        customer_name = known.name if known else None
    branch_id, branch_code = (branch.id, branch.code) if branch else (None, None)
    ctx = _ticket_context(payload.text, payload.channel.value, created_at, branch, customer_name)
    await session.rollback()  # release the connection before the LLM call

    # 2) Triage — no DB transaction held
    outcome = await triage.triage(ctx)

    # 3) Writes (one atomic transaction)
    try:
        async with session.begin():
            customer = await upsert_customer(
                session, payload.customer, outcome.result.detected_language.value
            )
            terms = await sla_terms(session, outcome.result.priority.value, created_at)
            ticket = Ticket(
                idempotency_key=idempotency_key,
                channel=payload.channel.value,
                customer_id=customer.id if customer else None,
                branch_id=branch_id,
                raw_text=payload.text,
                status=TicketStatus.OPEN.value,
                created_at=created_at,
                sla_deadline=terms.deadline,
            )
            _apply_triage(ticket, outcome)
            session.add(ticket)
            await session.flush()  # assigns id + ticket_number (RETURNING)

            channel_actor = f"channel:{payload.channel.value}"
            session.add_all(
                [
                    TicketEvent(
                        ticket_id=ticket.id,
                        event_type=TicketEventType.CREATED.value,
                        to_status="open",
                        actor=channel_actor,
                        created_at=created_at,
                    ),
                    TicketEvent(
                        ticket_id=ticket.id,
                        event_type=TicketEventType.TRIAGED.value,
                        actor="rules-fallback" if outcome.fallback_reason else "ai-triage",
                        note=_triage_note(outcome),
                        created_at=now,
                    ),
                ]
            )
            session.add_all(_llm_rows(ticket.id, outcome.attempts))

            escalation = EscalationOut(triggered=False)
            if ticket.priority == Priority.CRITICAL.value:
                nid = await queue_ticket_alert(
                    session, ticket, NotificationType.CRITICAL_ESCALATION, branch_code=branch_code
                )
                session.add(
                    TicketEvent(
                        ticket_id=ticket.id,
                        event_type=TicketEventType.ESCALATED.value,
                        actor="escalation-service",
                        note=f"Critical alert queued for " f"{ticket.department_code}",
                        created_at=now,
                    )
                )
                escalation = EscalationOut(triggered=True, notification_id=nid, target="outbox")
            ticket_id = ticket.id
    except IntegrityError as exc:
        await session.rollback()
        if idempotency_key and "idempotency_key" in str(exc.orig):
            await _idempotency_conflict(session, idempotency_key)  # concurrent duplicate → 409
        raise

    ticket = await load_ticket(session, str(ticket_id))
    log.info(
        "ticket.ingested",
        ticket_number=ticket.ticket_number,
        source=outcome.source.value,
        category=ticket.category,
        priority=ticket.priority,
        language=ticket.language,
        escalated=escalation.triggered,
    )
    return IngestResult(ticket=ticket, escalation=escalation, outcome=outcome)


# ───────────────────────────── status lifecycle ─────────────────────────────
async def change_status(session: AsyncSession, ident: str, update: StatusUpdate) -> Ticket:
    now = datetime.now(UTC)
    async with session.begin():
        ticket = await load_ticket(session, ident, for_update=True)
        current, target = ticket.status, update.status.value
        if current == target:
            return ticket  # idempotent no-op
        if target not in ALLOWED_TRANSITIONS[current]:
            raise ConflictError(
                "INVALID_TRANSITION",
                f"Cannot move ticket from '{current}' to '{target}'",
                {"from": current, "to": target, "allowed": sorted(ALLOWED_TRANSITIONS[current])},
            )

        if (
            target in (TicketStatus.IN_PROGRESS.value, TicketStatus.RESOLVED.value)
            and ticket.first_response_at is None
        ):
            ticket.first_response_at = now
        if target == TicketStatus.RESOLVED.value:
            ticket.resolved_at = now
        elif current == TicketStatus.RESOLVED.value and target == TicketStatus.IN_PROGRESS.value:
            ticket.resolved_at = None  # reopened

        ticket.status = target
        session.add(
            TicketEvent(
                ticket_id=ticket.id,
                event_type=TicketEventType.STATUS_CHANGED.value,
                from_status=current,
                to_status=target,
                actor=update.actor,
                note=update.note or ("Reopened" if current == TicketStatus.RESOLVED.value else None),
                created_at=now,
            )
        )
        await session.flush()

        # Resolved late but the sweeper hadn't flagged it yet → record the breach now.
        if (
            target == TicketStatus.RESOLVED.value
            and now > ticket.sla_deadline
            and ticket.sla_breached_at is None
        ):
            await record_breach(session, ticket, now, actor="status-update")
        ticket_id = ticket.id

    ticket = await load_ticket(session, str(ticket_id))
    log.info(
        "ticket.status_changed",
        ticket_number=ticket.ticket_number,
        from_status=current,
        to_status=target,
        sla_met=ticket.sla_met,
    )
    return ticket


# ───────────────────────────── re-triage ─────────────────────────────
async def retriage_ticket(session: AsyncSession, ident: str, triage: TriageService) -> RetriageResult:
    ticket = await load_ticket(session, ident)
    ctx = _ticket_context(
        ticket.raw_text,
        ticket.channel,
        ticket.created_at,
        ticket.branch,
        ticket.customer.name if ticket.customer else None,
    )
    ticket_id, branch_code = ticket.id, ticket.branch.code if ticket.branch else None
    await session.rollback()

    outcome = await triage.triage(ctx)
    now = datetime.now(UTC)

    async with session.begin():
        ticket = await load_ticket(session, str(ticket_id), for_update=True)
        before = {f: getattr(ticket, f) for f in TRIAGE_FIELDS}
        old_deadline = ticket.sla_deadline
        _apply_triage(ticket, outcome)
        if ticket.priority != before["priority"]:
            ticket.sla_deadline = (await sla_terms(session, ticket.priority, ticket.created_at)).deadline

        changes = {
            f: {"from": before[f], "to": getattr(ticket, f)}
            for f in TRIAGE_FIELDS
            if before[f] != getattr(ticket, f)
        }
        if ticket.sla_deadline != old_deadline:
            changes["sla_deadline"] = {
                "from": old_deadline.isoformat(),
                "to": ticket.sla_deadline.isoformat(),
            }

        session.add(
            TicketEvent(
                ticket_id=ticket.id,
                event_type=TicketEventType.RETRIAGED.value,
                actor="ai-triage",
                note=_triage_note(outcome)
                + (f"; changed: {', '.join(changes)}" if changes else "; no changes"),
                created_at=now,
            )
        )
        session.add_all(_llm_rows(ticket.id, outcome.attempts))
        await session.flush()

        escalation = EscalationOut(triggered=False)
        if ticket.priority == Priority.CRITICAL.value:
            nid = await queue_ticket_alert(
                session, ticket, NotificationType.CRITICAL_ESCALATION, branch_code=branch_code
            )
            if nid is not None:
                session.add(
                    TicketEvent(
                        ticket_id=ticket.id,
                        event_type=TicketEventType.ESCALATED.value,
                        actor="escalation-service",
                        note="Critical after re-triage",
                        created_at=now,
                    )
                )
            escalation = EscalationOut(
                triggered=nid is not None, notification_id=nid, target="outbox" if nid else None
            )

    ticket = await load_ticket(session, str(ticket_id))
    log.info(
        "ticket.retriaged",
        ticket_number=ticket.ticket_number,
        source=outcome.source.value,
        changed=list(changes),
    )
    return RetriageResult(ticket=ticket, changes=changes, escalation=escalation)


# ───────────────────────────── listing ─────────────────────────────
def encode_cursor(ticket: Ticket) -> str:
    raw = f"{ticket.created_at.isoformat()}|{ticket.id}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        ts, tid = raw.split("|", 1)
        return datetime.fromisoformat(ts), uuid.UUID(tid)
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise UnprocessableError("INVALID_CURSOR", "Malformed pagination cursor") from exc


@dataclass
class TicketFilters:
    status: list[str] | None = None
    priority: list[str] | None = None
    category: list[str] | None = None
    branch_code: str | None = None
    channel: str | None = None
    language: str | None = None
    issue_tag: str | None = None
    triage_source: str | None = None
    requires_human_review: bool | None = None
    breached: bool | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None
    q: str | None = None

    def apply(self, stmt: Select, now: datetime) -> Select:
        conds = []
        if self.status:
            conds.append(Ticket.status.in_(self.status))
        if self.priority:
            conds.append(Ticket.priority.in_(self.priority))
        if self.category:
            conds.append(Ticket.category.in_(self.category))
        if self.branch_code:
            conds.append(
                Ticket.branch_id.in_(select(Branch.id).where(Branch.code == self.branch_code.upper()))
            )
        for col, val in (
            (Ticket.channel, self.channel),
            (Ticket.language, self.language),
            (Ticket.issue_tag, self.issue_tag),
            (Ticket.triage_source, self.triage_source),
        ):
            if val:
                conds.append(col == val)
        if self.requires_human_review is not None:
            conds.append(Ticket.requires_human_review.is_(self.requires_human_review))
        if self.breached is not None:
            breached = or_(
                Ticket.sla_breached_at.is_not(None),
                and_(Ticket.status.in_(OPEN_STATUSES), Ticket.sla_deadline < now),
            )
            conds.append(breached if self.breached else ~breached)
        if self.created_from:
            conds.append(Ticket.created_at >= self.created_from)
        if self.created_to:
            conds.append(Ticket.created_at < self.created_to)
        if self.q:
            escaped = self.q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            like = f"%{escaped}%"
            conds.append(
                or_(
                    Ticket.raw_text.ilike(like),
                    Ticket.short_summary_en.ilike(like),
                    Ticket.ticket_number.ilike(like),
                )
            )
        return stmt.where(*conds) if conds else stmt


async def list_tickets(
    session: AsyncSession, filters: TicketFilters, limit: int, cursor: str | None
) -> tuple[list[Ticket], str | None]:
    now = datetime.now(UTC)
    stmt = filters.apply(select(Ticket), now).order_by(Ticket.created_at.desc(), Ticket.id.desc())
    if cursor:
        c_at, c_id = decode_cursor(cursor)
        stmt = stmt.where(tuple_(Ticket.created_at, Ticket.id) < tuple_(c_at, c_id))
    rows = list((await session.execute(stmt.limit(limit + 1))).unique().scalars())
    next_cursor = encode_cursor(rows[limit - 1]) if len(rows) > limit else None
    return rows[:limit], next_cursor


async def ticket_detail_extras(session: AsyncSession, ticket_id: uuid.UUID) -> tuple[list, list]:
    events = (
        (
            await session.execute(
                select(TicketEvent)
                .where(TicketEvent.ticket_id == ticket_id)
                .order_by(TicketEvent.created_at, TicketEvent.id)
            )
        )
        .scalars()
        .all()
    )
    calls = (
        (
            await session.execute(
                select(LlmCall).where(LlmCall.ticket_id == ticket_id).order_by(LlmCall.created_at, LlmCall.id)
            )
        )
        .scalars()
        .all()
    )
    return list(events), list(calls)


# ───────────────────────────── serialization ─────────────────────────────
def is_breached(ticket: Ticket, now: datetime) -> bool:
    if ticket.sla_breached_at is not None:
        return True
    return ticket.status in OPEN_STATUSES and ticket.sla_deadline < now


def to_ticket_out(ticket: Ticket, hours: dict[str, int], now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    entities = dict(ticket.entities or {})
    rationale = entities.pop("_priority_rationale", None)
    return TicketOut(
        id=ticket.id,
        ticket_number=ticket.ticket_number,
        status=ticket.status,
        channel=ticket.channel,
        language=ticket.language,
        branch=BranchOut(
            code=ticket.branch.code,
            name=ticket.branch.name,
            name_ar=ticket.branch.name_ar,
            city=ticket.branch.city,
        )
        if ticket.branch
        else None,
        customer=CustomerOut(
            id=ticket.customer.id,
            name=ticket.customer.name,
            external_ref=ticket.customer.external_ref,
            phone=ticket.customer.phone,
            email=ticket.customer.email,
            preferred_language=ticket.customer.preferred_language,
        )
        if ticket.customer
        else None,
        raw_text=ticket.raw_text,
        created_at=ticket.created_at,
        updated_at=ticket.updated_at,
        triage=TriageOut(
            source=ticket.triage_source,
            detected_language=ticket.language,
            category=ticket.category,
            priority=ticket.priority,
            priority_rationale=rationale,
            sentiment=ticket.sentiment,
            issue_tag=ticket.issue_tag,
            short_summary=ticket.short_summary_en,
            short_summary_localized=ticket.short_summary_localized,
            recommended_department=ticket.department_code,
            suggested_action=ticket.suggested_action,
            suggested_reply=ticket.suggested_reply,
            entities=entities,
            confidence=ticket.triage_confidence,
            requires_human_review=ticket.requires_human_review,
        ),
        sla=SlaOut(
            policy_priority=ticket.priority,
            policy_resolution_hours=hours.get(ticket.priority),
            sla_deadline=ticket.sla_deadline,
            first_response_at=ticket.first_response_at,
            resolved_at=ticket.resolved_at,
            sla_breached_at=ticket.sla_breached_at,
            is_breached=is_breached(ticket, now),
            sla_met=ticket.sla_met,
            resolution_hours=float(ticket.resolution_hours) if ticket.resolution_hours is not None else None,
        ),
    ).model_dump()


def to_detail(
    ticket: Ticket, hours: dict[str, int], events: list[TicketEvent], calls: list[LlmCall]
) -> TicketDetail:
    return TicketDetail(
        **to_ticket_out(ticket, hours),
        events=[TicketEventOut.model_validate(e, from_attributes=True) for e in events],
        llm_calls=[LlmAttemptOut.model_validate(c, from_attributes=True) for c in calls],
    )


def to_summary(ticket: Ticket, now: datetime) -> TicketSummary:
    return TicketSummary(
        id=ticket.id,
        ticket_number=ticket.ticket_number,
        created_at=ticket.created_at,
        status=ticket.status,
        priority=ticket.priority,
        category=ticket.category,
        issue_tag=ticket.issue_tag,
        sentiment=ticket.sentiment,
        language=ticket.language,
        channel=ticket.channel,
        branch_code=ticket.branch.code if ticket.branch else None,
        short_summary=ticket.short_summary_en,
        short_summary_localized=ticket.short_summary_localized,
        sla_deadline=ticket.sla_deadline,
        is_breached=is_breached(ticket, now),
        requires_human_review=ticket.requires_human_review,
        triage_source=ticket.triage_source,
    )
