"""Deterministic SQL analytics endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.schemas.analytics_api import BranchesResponse, OverviewResponse, ThemesResponse
from app.services import analytics_service as svc

router = APIRouter(prefix="/api/analytics", tags=["analytics"])

AsOf = Annotated[datetime | None, Query(description="End of the current window (default: now, UTC)")]
WindowDays = Annotated[int, Query(ge=1, le=90, description="Window length in days")]
BranchCode = Annotated[str | None, Query(max_length=16, description="Restrict to one branch, e.g. ALX-02")]
_ERR = {"model": dict, "description": "Error envelope"}


@router.get(
    "/overview",
    response_model=OverviewResponse,
    responses={422: _ERR},
    summary="KPIs with week-over-week deltas, breakdowns, status snapshot and SLA risk",
)
async def overview(
    session: AsyncSession = Depends(get_session),
    as_of: AsOf = None,
    window_days: WindowDays = 7,
    branch_code: BranchCode = None,
) -> dict:
    w = svc.resolve_window(as_of, window_days)
    code = await svc.validate_branch(session, branch_code)
    return await svc.overview(session, w, code)


@router.get(
    "/themes",
    response_model=ThemesResponse,
    responses={422: _ERR},
    summary="Top recurring issue themes with branch hotspots and sample summaries",
)
async def themes(
    session: AsyncSession = Depends(get_session),
    as_of: AsOf = None,
    window_days: WindowDays = 7,
    limit: Annotated[int, Query(ge=1, le=50)] = 5,
    branch_code: BranchCode = None,
) -> dict:
    w = svc.resolve_window(as_of, window_days)
    code = await svc.validate_branch(session, branch_code)
    return await svc.themes(session, w, code, limit)


@router.get(
    "/branches",
    response_model=BranchesResponse,
    responses={422: _ERR},
    summary="Per-branch volume, SLA performance and live backlog",
)
async def branches(
    session: AsyncSession = Depends(get_session),
    as_of: AsOf = None,
    window_days: WindowDays = 7,
    branch_code: BranchCode = None,
) -> dict:
    w = svc.resolve_window(as_of, window_days)
    code = await svc.validate_branch(session, branch_code)
    return await svc.branches(session, w, code)
