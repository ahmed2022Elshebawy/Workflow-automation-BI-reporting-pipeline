"""Transactional outbox writer for alerts.

Alerts are written in the SAME transaction as the ticket change that caused them, so an alert
is never lost (ticket committed but alert not) nor sent for a change that rolled back.
A unique (ticket_id, type) constraint makes queueing idempotent.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.base import NO_VALUE

from app.config import Settings, get_settings
from app.logging_config import get_logger
from app.models import Department, Notification, Ticket
from app.schemas.enums import NotificationStatus, NotificationTarget, NotificationType

log = get_logger("escalation")


def loaded_branch_code(ticket: Ticket) -> str | None:
    """Branch code if the relationship is already loaded — never triggers I/O (async-safe)."""
    branch = inspect(ticket).attrs.branch.loaded_value
    return None if branch in (NO_VALUE, None) else branch.code


def alert_payload(ticket: Ticket, kind: NotificationType, branch_code: str | None = None) -> dict[str, Any]:
    return {
        "kind": kind.value,
        "ticket_id": str(ticket.id),
        "ticket_number": ticket.ticket_number,
        "priority": ticket.priority,
        "category": ticket.category,
        "issue_tag": ticket.issue_tag,
        "branch_code": branch_code or loaded_branch_code(ticket),
        "department": ticket.department_code,
        "language": ticket.language,
        "summary": ticket.short_summary_en,
        "status": ticket.status,
        "created_at": ticket.created_at.isoformat() if ticket.created_at else None,
        "sla_deadline": ticket.sla_deadline.isoformat() if ticket.sla_deadline else None,
    }


async def _route(session: AsyncSession, department_code: str, settings: Settings) -> tuple[str, str | None]:
    """Department-specific webhook > global ALERT_WEBHOOK_URL > structured log."""
    dept_url = (
        await session.execute(
            select(Department.escalation_webhook_url).where(Department.code == department_code)
        )
    ).scalar_one_or_none()
    url = dept_url or settings.alert_webhook_url
    return (NotificationTarget.WEBHOOK.value, url) if url else (NotificationTarget.LOG.value, None)


async def queue_ticket_alert(
    session: AsyncSession,
    ticket: Ticket,
    kind: NotificationType,
    settings: Settings | None = None,
    *,
    branch_code: str | None = None,
) -> int | None:
    """Queue an alert for a ticket. Returns the notification id, or None if one already exists."""
    settings = settings or get_settings()
    target, destination = await _route(session, ticket.department_code, settings)
    stmt = (
        pg_insert(Notification)
        .values(
            type=kind.value,
            ticket_id=ticket.id,
            target=target,
            destination=destination,
            payload=alert_payload(ticket, kind, branch_code),
            status=NotificationStatus.PENDING.value,
        )
        .on_conflict_do_nothing(constraint="uq_notification_per_ticket")
        .returning(Notification.id)
    )
    notification_id = (await session.execute(stmt)).scalar_one_or_none()
    if notification_id is not None:
        log.info(
            "alert.queued",
            kind=kind.value,
            ticket_number=ticket.ticket_number,
            target=target,
            notification_id=notification_id,
        )
    return notification_id
