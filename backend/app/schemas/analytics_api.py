"""Response models for analytics endpoints (documentation + validation of SQL output)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class Period(BaseModel):
    start: str
    end: str


class KpiValue(BaseModel):
    current: float | int | None
    prior: float | int | None
    wow_change_pct: float | None
    wow_change_pp: float | None = None
    direction: Literal["up", "down", "flat"] | None
    better_when: Literal["up", "down"]
    assessment: Literal["improved", "worsened", "unchanged"] | None


class Kpis(BaseModel):
    total_tickets: KpiValue
    open_backlog: KpiValue
    resolved_tickets: KpiValue
    avg_resolution_hours: KpiValue
    sla_compliance_rate_pct: KpiValue
    sla_breaches: KpiValue
    critical_tickets: KpiValue


class CategoryRow(BaseModel):
    category: str
    current: int
    prior: int
    change: int
    wow_change_pct: float | None
    share_pct: float | None


class PriorityRow(BaseModel):
    priority: str
    current: int
    prior: int
    change: int
    wow_change_pct: float | None
    share_pct: float | None


class StatusSnapshot(BaseModel):
    open: int
    in_progress: int
    resolved: int
    closed: int
    total: int
    unresolved_at_as_of: int
    resolved_by_as_of: int


class SlaRisk(BaseModel):
    open_tickets: int
    open_breached: int
    due_next_4h: int
    open_critical: int
    open_critical_breached: int
    open_needing_review: int
    oldest_open_hours: float | int


class OverviewResponse(BaseModel):
    as_of: str
    window_days: int
    branch_code: str | None
    current_period: Period
    prior_period: Period
    kpis: Kpis
    by_category: list[CategoryRow]
    by_priority: list[PriorityRow]
    status_snapshot: StatusSnapshot
    sla_risk: SlaRisk
    generated_at: str


class BranchCount(BaseModel):
    branch_code: str
    count: int


class ThemeRow(BaseModel):
    issue_tag: str
    label_en: str
    label_ar: str | None
    category: str
    current: int
    prior: int
    change: int
    wow_change_pct: float | None
    share_pct: float | None
    top_branches: list[BranchCount]
    sample_summaries: list[str]
    sample_summaries_localized: list[str]


class ThemesResponse(BaseModel):
    as_of: str
    window_days: int
    branch_code: str | None
    current_period: Period
    prior_period: Period
    themes: list[ThemeRow]


class BranchRow(BaseModel):
    branch_code: str
    branch_name: str
    city: str
    current: int
    prior: int
    change: int
    wow_change_pct: float | None
    critical_current: int
    sla_breaches: int
    sla_compliance_rate_pct: float | None
    open_backlog: int
    open_breached: int
    top_issue_tag: str | None
    top_issue_tag_count: int


class BranchesResponse(BaseModel):
    as_of: str
    window_days: int
    current_period: Period
    prior_period: Period
    branches: list[BranchRow]
