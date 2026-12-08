"""Request/response models for the executive-brief endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.analytics_api import Period
from app.schemas.brief import ExecutiveBrief


class BriefRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    as_of: datetime | None = Field(None, description="End of the current window; defaults to now (UTC)")
    window_days: int = Field(7, ge=1, le=90)
    force_regenerate: bool = Field(
        False, description="Ignore a brief generated for this window in the last hour"
    )


class GroundingOut(BaseModel):
    passed: bool
    issues: list[dict[str, Any]]


class BriefOut(BaseModel):
    id: uuid.UUID
    created_at: datetime
    as_of: datetime
    window_days: int
    current_period: Period
    prior_period: Period
    source: str = Field(description="'llm' or 'template_fallback'")
    trigger: str
    model: str | None
    cached: bool
    grounding: GroundingOut
    brief: ExecutiveBrief
    metrics_snapshot: dict[str, Any]


class BriefSummary(BaseModel):
    id: uuid.UUID
    created_at: datetime
    as_of: datetime
    window_days: int
    headline: str
    overall_trend: str
    source: str
    trigger: str
    grounding_passed: bool


class BriefListResponse(BaseModel):
    items: list[BriefSummary]
    count: int
    next_cursor: str | None
