"""Ticket endpoints: ingest, list, live feed, detail, status lifecycle, re-triage."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_triage_service
from app.core.security import require_api_key
from app.db.session import get_session
from app.models import Ticket
from app.scheduler.jobs import dispatch_job
from app.schemas.enums import Category, Channel, Language, Priority, TicketStatus, TriageSource
from app.schemas.tickets_api import (
    IngestRequest,
    IngestResponse,
    RetriageResponse,
    StatusUpdate,
    TicketDetail,
    TicketListResponse,
    TicketOut,
)
from app.services import ticket_service as svc
from app.services.triage_service import TriageService

router = APIRouter(prefix="/api/tickets", tags=["tickets"])

_ERR = {"model": dict, "description": "Error envelope"}
ERROR_RESPONSES = {401: _ERR, 404: _ERR, 409: _ERR, 422: _ERR}

IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        max_length=128,
        pattern=r"^[\w.:-]{1,128}$",
        description="Client-generated key; a repeat returns 409 with the existing ticket id",
    ),
]


@router.post(
    "/ingest",
    response_model=IngestResponse,
    status_code=status.HTTP_201_CREATED,
    responses=ERROR_RESPONSES,
    dependencies=[Depends(require_api_key)],
    summary="Ingest a raw ticket: AI triage → SLA → escalation",
)
async def ingest(
    payload: IngestRequest,
    background: BackgroundTasks,
    idempotency_key: IdempotencyKey = None,
    session: AsyncSession = Depends(get_session),
    triage: TriageService = Depends(get_triage_service),
) -> IngestResponse:
    result = await svc.ingest_ticket(session, payload, triage, idempotency_key)
    if result.escalation.triggered:
        background.add_task(dispatch_job)  # deliver the Critical alert now, not at the next tick
    hours = await svc.policy_hours(session)
    return IngestResponse(**svc.to_ticket_out(result.ticket, hours), escalation=result.escalation)


@router.get("", response_model=TicketListResponse, summary="List tickets (filters + cursor pagination)")
async def list_tickets(
    session: AsyncSession = Depends(get_session),
    status_: Annotated[list[TicketStatus] | None, Query(alias="status")] = None,
    priority: Annotated[list[Priority] | None, Query()] = None,
    category: Annotated[list[Category] | None, Query()] = None,
    branch_code: Annotated[str | None, Query(max_length=16)] = None,
    channel: Channel | None = None,
    language: Language | None = None,
    issue_tag: Annotated[str | None, Query(max_length=40)] = None,
    triage_source: TriageSource | None = None,
    requires_human_review: bool | None = None,
    breached: bool | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    q: Annotated[
        str | None, Query(min_length=2, max_length=100, description="Search text/summary/number")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: str | None = None,
) -> TicketListResponse:
    filters = svc.TicketFilters(
        status=[s.value for s in status_] if status_ else None,
        priority=[p.value for p in priority] if priority else None,
        category=[c.value for c in category] if category else None,
        branch_code=branch_code,
        channel=channel.value if channel else None,
        language=language.value if language else None,
        issue_tag=issue_tag,
        triage_source=triage_source.value if triage_source else None,
        requires_human_review=requires_human_review,
        breached=breached,
        created_from=created_from,
        created_to=created_to,
        q=q,
    )
    rows, next_cursor = await svc.list_tickets(session, filters, limit, cursor)
    now = datetime.now(UTC)
    items = [svc.to_summary(t, now) for t in rows]
    return TicketListResponse(items=items, count=len(items), next_cursor=next_cursor)


@router.get("/recent", response_model=TicketListResponse, summary="Live feed of the newest tickets")
async def recent(
    session: AsyncSession = Depends(get_session),
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    critical_only: bool = False,
    open_only: bool = False,
) -> TicketListResponse:
    stmt = select(Ticket).order_by(Ticket.created_at.desc(), Ticket.id.desc()).limit(limit)
    if critical_only:
        stmt = stmt.where(Ticket.priority == Priority.CRITICAL.value)
    if open_only:
        stmt = stmt.where(Ticket.status.in_(("open", "in_progress")))
    rows = (await session.execute(stmt)).unique().scalars().all()
    now = datetime.now(UTC)
    items = [svc.to_summary(t, now) for t in rows]
    return TicketListResponse(items=items, count=len(items), next_cursor=None)


@router.get(
    "/{ticket_id}",
    response_model=TicketDetail,
    responses=ERROR_RESPONSES,
    summary="Ticket detail with event audit trail and LLM attempts (UUID or TKT-number)",
)
async def get_ticket(ticket_id: str, session: AsyncSession = Depends(get_session)) -> TicketDetail:
    ticket = await svc.load_ticket(session, ticket_id)
    events, calls = await svc.ticket_detail_extras(session, ticket.id)
    return svc.to_detail(ticket, await svc.policy_hours(session), events, calls)


@router.patch(
    "/{ticket_id}/status",
    response_model=TicketOut,
    responses=ERROR_RESPONSES,
    dependencies=[Depends(require_api_key)],
    summary="Move a ticket through its lifecycle",
)
async def update_status(
    ticket_id: str, update: StatusUpdate, session: AsyncSession = Depends(get_session)
) -> TicketOut:
    ticket = await svc.change_status(session, ticket_id, update)
    return TicketOut(**svc.to_ticket_out(ticket, await svc.policy_hours(session)))


@router.post(
    "/{ticket_id}/retriage",
    response_model=RetriageResponse,
    responses=ERROR_RESPONSES,
    dependencies=[Depends(require_api_key)],
    summary="Re-run AI triage (e.g. after a rules fallback)",
)
async def retriage(
    ticket_id: str,
    background: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    triage: TriageService = Depends(get_triage_service),
) -> RetriageResponse:
    result = await svc.retriage_ticket(session, ticket_id, triage)
    if result.escalation.triggered:
        background.add_task(dispatch_job)
    return RetriageResponse(
        **svc.to_ticket_out(result.ticket, await svc.policy_hours(session)),
        changes=result.changes,
        escalation=result.escalation,
    )
