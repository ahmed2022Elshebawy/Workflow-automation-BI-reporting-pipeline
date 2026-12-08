"""Outbox / escalation log."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.models import Notification
from app.schemas.enums import NotificationStatus, NotificationType
from app.schemas.tickets_api import NotificationListResponse, NotificationOut

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


def _mask(url: str | None) -> str | None:
    """Never echo full webhook URLs (they often embed secrets)."""
    if not url:
        return None
    scheme, _, rest = url.partition("://")
    return f"{scheme}://{rest.split('/')[0]}/…" if rest else "…"


@router.get("", response_model=NotificationListResponse, summary="List queued/sent/failed alerts")
async def list_notifications(
    session: AsyncSession = Depends(get_session),
    status: NotificationStatus | None = None,
    type: NotificationType | None = None,  # noqa: A002 - public query param name
    ticket_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> NotificationListResponse:
    stmt = select(Notification).order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit)
    if status:
        stmt = stmt.where(Notification.status == status.value)
    if type:
        stmt = stmt.where(Notification.type == type.value)
    if ticket_id:
        stmt = stmt.where(Notification.ticket_id == ticket_id)
    rows = (await session.execute(stmt)).scalars().all()
    items = [
        NotificationOut(
            id=n.id,
            type=n.type,
            status=n.status,
            target=n.target,
            destination=_mask(n.destination),
            ticket_id=n.ticket_id,
            ticket_number=(n.payload or {}).get("ticket_number"),
            attempts=n.attempts,
            last_error=n.last_error,
            payload=n.payload,
            created_at=n.created_at,
            sent_at=n.sent_at,
        )
        for n in rows
    ]
    return NotificationListResponse(items=items, count=len(items))
