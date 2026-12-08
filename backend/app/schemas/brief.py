"""LLM output contract for the C-suite executive brief (the `record_executive_brief` tool)."""

from __future__ import annotations

from enum import Enum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.enums import Category, Confidence, Department

# Dotted path into the metrics snapshot, e.g. "kpis.sla_compliance_rate_pct" or
# "branch_hotspots.ALX-02.open_breached". Existence is verified by the grounding guard.
MetricKey = Annotated[str, Field(pattern=r"^[A-Za-z0-9_./ -]{3,120}$")]

NUMBERS_NOTE = "Any number must be copied exactly from the metrics snapshot; never calculate."


class OverallTrend(str, Enum):
    IMPROVING = "Improving"
    STABLE = "Stable"
    DETERIORATING = "Deteriorating"
    MIXED = "Mixed"


class TimeHorizon(str, Enum):
    IMMEDIATE = "Immediate (this week)"
    SHORT_TERM = "Short-term (30 days)"
    STRATEGIC = "Strategic (this quarter)"


class BriefPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    headline: str = Field(..., min_length=5, max_length=120)
    detail: str = Field(..., min_length=10, max_length=600, description=NUMBERS_NOTE)
    evidence_metric_keys: list[MetricKey] = Field(..., min_length=1, max_length=5)


class RootCausePattern(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pattern: str = Field(..., min_length=5, max_length=160)
    explanation: str = Field(..., min_length=10, max_length=600, description=NUMBERS_NOTE)
    affected_categories: list[Category] = Field(..., min_length=1, max_length=5)
    supporting_issue_tags: list[str] = Field(..., min_length=1, max_length=5)
    evidence_metric_keys: list[MetricKey] = Field(..., min_length=1, max_length=5)
    confidence: Confidence


class ManagementAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rank: int = Field(..., ge=1, le=3)
    action: str = Field(..., min_length=5, max_length=200)
    owner_department: Department
    rationale: str = Field(..., min_length=10, max_length=500, description=NUMBERS_NOTE)
    expected_impact: str = Field(
        ..., min_length=5, max_length=300, description="Qualitative; no invented numbers."
    )
    time_horizon: TimeHorizon
    evidence_metric_keys: list[MetricKey] = Field(..., min_length=1, max_length=5)


class ExecutiveBrief(BaseModel):
    model_config = ConfigDict(extra="forbid")

    headline: str = Field(..., min_length=10, max_length=200, description="One-sentence C-suite summary.")
    overall_trend: OverallTrend
    key_wins: list[BriefPoint] = Field(..., min_length=1, max_length=4)
    operational_bottlenecks: list[BriefPoint] = Field(..., min_length=1, max_length=4)
    root_cause_patterns: list[RootCausePattern] = Field(..., min_length=1, max_length=3)
    recommended_actions: list[ManagementAction] = Field(..., min_length=3, max_length=3)
    data_caveats: list[Annotated[str, Field(max_length=300)]] = Field(default_factory=list, max_length=3)

    @field_validator("recommended_actions")
    @classmethod
    def _ranks(cls, v: list[ManagementAction]) -> list[ManagementAction]:
        if sorted(a.rank for a in v) != [1, 2, 3]:
            raise ValueError("recommended_actions must be ranked exactly 1, 2 and 3")
        return sorted(v, key=lambda a: a.rank)
