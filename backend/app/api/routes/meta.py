"""System metadata for the dashboard header: LLM mode, SLA policies, branches, auth, scheduler."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import __version__
from app.config import Settings, get_settings
from app.db.session import get_session
from app.llm.base import LLMClient
from app.llm.factory import get_llm_client
from app.models import Branch, SlaPolicy

router = APIRouter(prefix="/api", tags=["meta"])

PRIORITY_ORDER = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}

_MODE_LABELS = {"anthropic": "Anthropic Live", "openai": "OpenAI Live"}


class LlmInfo(BaseModel):
    provider: str
    model: str
    mode_label: str


class SlaPolicyOut(BaseModel):
    priority: str
    resolution_hours: int
    first_response_minutes: int


class BranchInfoOut(BaseModel):
    code: str
    name: str
    name_ar: str | None
    city: str
    country_code: str


class SchedulerInfo(BaseModel):
    enabled: bool
    brief_cron: str
    report_tz: str


class MetaResponse(BaseModel):
    version: str
    llm: LlmInfo
    sla_policies: list[SlaPolicyOut]
    branches: list[BranchInfoOut]
    auth_required: bool
    scheduler: SchedulerInfo


@router.get("/meta", response_model=MetaResponse, summary="System info for dashboards and health pills")
async def meta(
    session: AsyncSession = Depends(get_session),
    client: LLMClient = Depends(get_llm_client),
    settings: Settings = Depends(get_settings),
) -> MetaResponse:
    policies = (await session.execute(select(SlaPolicy))).scalars().all()
    branches = (
        (await session.execute(select(Branch).where(Branch.is_active).order_by(Branch.code))).scalars().all()
    )
    return MetaResponse(
        version=__version__,
        llm=LlmInfo(
            provider=client.provider,
            model=client.model,
            mode_label=_MODE_LABELS.get(client.provider, "Offline Mock"),
        ),
        sla_policies=[
            SlaPolicyOut(
                priority=p.priority,
                resolution_hours=p.resolution_hours,
                first_response_minutes=p.first_response_minutes,
            )
            for p in sorted(policies, key=lambda p: PRIORITY_ORDER.get(p.priority, 9))
        ],
        branches=[
            BranchInfoOut(
                code=b.code, name=b.name, name_ar=b.name_ar, city=b.city, country_code=b.country_code
            )
            for b in branches
        ],
        auth_required=bool(settings.api_key and settings.api_key.get_secret_value()),
        scheduler=SchedulerInfo(
            enabled=settings.scheduler_enabled, brief_cron=settings.brief_cron, report_tz=settings.report_tz
        ),
    )
