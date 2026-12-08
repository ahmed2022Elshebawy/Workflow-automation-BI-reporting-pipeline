"""Executive BI digest endpoints."""

from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Response, status
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError, UnprocessableError
from app.core.security import require_api_key
from app.db.session import get_session
from app.llm.base import LLMClient
from app.llm.factory import get_llm_client
from app.models import ExecutiveBriefRecord
from app.scheduler.jobs import dispatch_job
from app.schemas.analytics_api import Period
from app.schemas.brief import ExecutiveBrief
from app.schemas.reports_api import BriefListResponse, BriefOut, BriefRequest, BriefSummary, GroundingOut
from app.services.brief_service import BriefService

router = APIRouter(prefix="/api/reports", tags=["reports"])
_ERR = {"model": dict, "description": "Error envelope"}


def get_brief_service(client: LLMClient = Depends(get_llm_client)) -> BriefService:
    return BriefService(client)


def to_brief_out(r: ExecutiveBriefRecord, cached: bool) -> BriefOut:
    return BriefOut(
        id=r.id,
        created_at=r.created_at,
        as_of=r.as_of,
        window_days=r.window_days,
        current_period=Period(start=r.current_start.isoformat(), end=r.current_end.isoformat()),
        prior_period=Period(start=r.prior_start.isoformat(), end=r.prior_end.isoformat()),
        source=r.source,
        trigger=r.trigger,
        model=r.model,
        cached=cached,
        grounding=GroundingOut(passed=r.grounding_passed, issues=r.grounding_issues or []),
        brief=ExecutiveBrief.model_validate(r.brief),
        metrics_snapshot=r.metrics_snapshot,
    )


@router.post(
    "/executive-brief",
    response_model=BriefOut,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"model": BriefOut, "description": "Cached brief returned"}, 401: _ERR, 422: _ERR},
    dependencies=[Depends(require_api_key)],
    summary="Generate (or return the cached) grounded C-suite brief",
)
async def create_brief(
    response: Response,
    background: BackgroundTasks,
    body: BriefRequest | None = None,
    session: AsyncSession = Depends(get_session),
    service: BriefService = Depends(get_brief_service),
) -> BriefOut:
    body = body or BriefRequest()
    outcome = await service.generate(
        session, as_of=body.as_of, window_days=body.window_days, force_regenerate=body.force_regenerate
    )
    if outcome.cached:
        response.status_code = status.HTTP_200_OK
    else:
        background.add_task(dispatch_job)  # deliver brief_ready now
    return to_brief_out(outcome.record, outcome.cached)


@router.get(
    "/executive-brief/latest",
    response_model=BriefOut,
    responses={404: _ERR},
    summary="Most recent executive brief",
)
async def latest_brief(
    session: AsyncSession = Depends(get_session),
    window_days: Annotated[int | None, Query(ge=1, le=90)] = None,
) -> BriefOut:
    stmt = select(ExecutiveBriefRecord).order_by(ExecutiveBriefRecord.created_at.desc()).limit(1)
    if window_days:
        stmt = stmt.where(ExecutiveBriefRecord.window_days == window_days)
    record = (await session.execute(stmt)).scalar_one_or_none()
    if record is None:
        raise NotFoundError("ExecutiveBrief", "latest")
    return to_brief_out(record, cached=True)


def _encode(r: ExecutiveBriefRecord) -> str:
    return base64.urlsafe_b64encode(f"{r.created_at.isoformat()}|{r.id}".encode()).decode().rstrip("=")


def _decode(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        ts, rid = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode().split("|", 1)
        return datetime.fromisoformat(ts), uuid.UUID(rid)
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise UnprocessableError("INVALID_CURSOR", "Malformed pagination cursor") from exc


@router.get(
    "/executive-briefs",
    response_model=BriefListResponse,
    responses={422: _ERR},
    summary="Brief history (newest first, cursor pagination)",
)
async def list_briefs(
    session: AsyncSession = Depends(get_session),
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
    cursor: str | None = None,
    window_days: Annotated[int | None, Query(ge=1, le=90)] = None,
) -> BriefListResponse:
    stmt = select(ExecutiveBriefRecord).order_by(
        ExecutiveBriefRecord.created_at.desc(), ExecutiveBriefRecord.id.desc()
    )
    if window_days:
        stmt = stmt.where(ExecutiveBriefRecord.window_days == window_days)
    if cursor:
        c_at, c_id = _decode(cursor)
        stmt = stmt.where(
            tuple_(ExecutiveBriefRecord.created_at, ExecutiveBriefRecord.id) < tuple_(c_at, c_id)
        )
    rows = list((await session.execute(stmt.limit(limit + 1))).scalars())
    nxt = _encode(rows[limit - 1]) if len(rows) > limit else None
    items = [
        BriefSummary(
            id=r.id,
            created_at=r.created_at,
            as_of=r.as_of,
            window_days=r.window_days,
            headline=r.brief.get("headline", ""),
            overall_trend=r.brief.get("overall_trend", ""),
            source=r.source,
            trigger=r.trigger,
            grounding_passed=r.grounding_passed,
        )
        for r in rows[:limit]
    ]
    return BriefListResponse(items=items, count=len(items), next_cursor=nxt)


@router.get(
    "/executive-briefs/{brief_id}",
    response_model=BriefOut,
    responses={404: _ERR},
    summary="One executive brief by id",
)
async def get_brief(brief_id: uuid.UUID, session: AsyncSession = Depends(get_session)) -> BriefOut:
    record = await session.get(ExecutiveBriefRecord, brief_id)
    if record is None:
        raise NotFoundError("ExecutiveBrief", str(brief_id))
    return to_brief_out(record, cached=True)
