"""SLA policy lookup, deadline calculation and breach detection — all deterministic."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.logging_config import get_logger
from app.models import SlaPolicy, Ticket, TicketEvent
from app.schemas.enums import OPEN_STATUSES, NotificationType, TicketEventType
from app.services.escalation_service import queue_ticket_alert

log = get_logger("sla")


@dataclass(frozen=True)
class SlaTerms:
    priority: str
    resolution_hours: int
    first_response_minutes: int
    deadline: datetime


def compute_deadline(created_at: datetime, resolution_hours: int) -> datetime:
    """Calendar-hour SLA: deadline = created_at + resolution_hours."""
    if created_at.tzinfo is None:
        raise ValueError("created_at must be timezone-aware")
    return created_at + timedelta(hours=resolution_hours)


async def sla_terms(session: AsyncSession, priority: str, created_at: datetime) -> SlaTerms:
    policy = await session.get(SlaPolicy, priority)
    if policy is None:  # pragma: no cover - guarded by FK + migration seed data
        raise AppError(500, "SLA_POLICY_MISSING", f"No SLA policy configured for priority {priority!r}")
    return SlaTerms(
        priority=priority,
        resolution_hours=policy.resolution_hours,
        first_response_minutes=policy.first_response_minutes,
        deadline=compute_deadline(created_at, policy.resolution_hours),
    )


async def record_breach(
    session: AsyncSession, ticket: Ticket, at: datetime, *, actor: str = "sla-sweeper"
) -> bool:
    """Mark a ticket as breached (idempotent), add an audit event and queue an alert."""
    if ticket.sla_breached_at is not None:
        return False
    ticket.sla_breached_at = at
    session.add(
        TicketEvent(
            ticket_id=ticket.id,
            event_type=TicketEventType.SLA_BREACHED.value,
            actor=actor,
            note=f"Exceeded resolution SLA (deadline {ticket.sla_deadline.isoformat()})",
            created_at=at,
        )
    )
    await session.flush()
    await queue_ticket_alert(session, ticket, NotificationType.SLA_BREACH)
    return True


async def sweep_breaches(session: AsyncSession, now: datetime | None = None, limit: int = 500) -> list[str]:
    """Find open tickets past their deadline that aren't flagged yet. Caller owns the transaction."""
    now = now or datetime.now(UTC)
    rows = (
        (
            await session.execute(
                select(Ticket)
                .where(
                    Ticket.status.in_(OPEN_STATUSES),
                    Ticket.sla_deadline <= now,
                    Ticket.sla_breached_at.is_(None),
                )
                .order_by(Ticket.sla_deadline)
                .limit(limit)
                .with_for_update(skip_locked=True, of=Ticket)
            )
        )
        .unique()
        .scalars()
        .all()
    )

    breached = []
    for ticket in rows:
        if await record_breach(session, ticket, now):
            breached.append(ticket.ticket_number)
    if breached:
        log.info("sla.sweep", breached=len(breached), tickets=breached[:20])
    return breached
