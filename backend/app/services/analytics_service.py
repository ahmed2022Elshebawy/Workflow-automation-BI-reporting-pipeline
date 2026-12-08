"""Assemble analytics responses and the executive-brief metrics snapshot from the SQL queries.

Python here only reshapes rows returned by SQL (list → keyed dict, adds labels). It never
computes a KPI, ratio or delta — those all come from app/analytics/sql/*.sql.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics.queries import run_query
from app.core.errors import UnprocessableError
from app.core.taxonomy import issue_catalog
from app.models import Branch, SlaPolicy

MAX_FUTURE_SKEW = timedelta(minutes=5)


@dataclass(frozen=True)
class Window:
    as_of: datetime
    window_days: int

    @property
    def current_start(self) -> datetime:
        return self.as_of - timedelta(days=self.window_days)

    @property
    def prior_start(self) -> datetime:
        return self.as_of - timedelta(days=2 * self.window_days)

    def periods(self) -> dict[str, dict[str, str]]:
        return {
            "current": {"start": self.current_start.isoformat(), "end": self.as_of.isoformat()},
            "prior": {"start": self.prior_start.isoformat(), "end": self.current_start.isoformat()},
        }

    def labels(self) -> dict[str, str]:
        def lab(a: datetime, b: datetime) -> str:
            last = b - timedelta(seconds=1)
            return f"{a:%d %b %Y} – {last:%d %b %Y}"

        return {
            "current": lab(self.current_start, self.as_of),
            "prior": lab(self.prior_start, self.current_start),
        }


def resolve_window(as_of: datetime | None, window_days: int) -> Window:
    now = datetime.now(UTC)
    if as_of is None:
        as_of = now
    elif as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=UTC)  # naive timestamps are interpreted as UTC
    as_of = as_of.astimezone(UTC)
    if as_of > now + MAX_FUTURE_SKEW:
        raise UnprocessableError("INVALID_AS_OF", "as_of cannot be in the future")
    if not 1 <= window_days <= 90:
        raise UnprocessableError("INVALID_WINDOW", "window_days must be between 1 and 90")
    return Window(as_of=as_of.replace(microsecond=0), window_days=window_days)


async def validate_branch(session: AsyncSession, branch_code: str | None) -> str | None:
    if not branch_code:
        return None
    code = branch_code.upper()
    exists = (await session.execute(select(Branch.id).where(Branch.code == code))).scalar_one_or_none()
    if exists is None:
        codes = (await session.execute(select(Branch.code).order_by(Branch.code))).scalars().all()
        raise UnprocessableError(
            "UNKNOWN_BRANCH", f"Unknown branch_code {branch_code!r}", {"valid_branch_codes": list(codes)}
        )
    return code


def _params(w: Window, branch_code: str | None, **extra: Any) -> dict[str, Any]:
    return {"as_of": w.as_of, "window_days": w.window_days, "branch_code": branch_code, **extra}


# ───────────────────────────── API payloads ─────────────────────────────
async def overview(session: AsyncSession, w: Window, branch_code: str | None) -> dict[str, Any]:
    kpi_rows = await run_query(session, "kpi_window", **_params(w, branch_code))
    by_category = await run_query(session, "breakdown_category", **_params(w, branch_code))
    by_priority = await run_query(session, "breakdown_priority", **_params(w, branch_code))
    status = (await run_query(session, "status_snapshot", as_of=w.as_of, branch_code=branch_code))[0]
    risk = (await run_query(session, "sla_risk", as_of=w.as_of, branch_code=branch_code))[0]
    return {
        "as_of": w.as_of.isoformat(),
        "window_days": w.window_days,
        "branch_code": branch_code,
        "current_period": w.periods()["current"],
        "prior_period": w.periods()["prior"],
        "kpis": {r.pop("metric"): r for r in kpi_rows},
        "by_category": by_category,
        "by_priority": by_priority,
        "status_snapshot": status,
        "sla_risk": risk,
        "generated_at": datetime.now(UTC).isoformat(),
    }


async def themes(session: AsyncSession, w: Window, branch_code: str | None, limit: int) -> dict[str, Any]:
    rows = await run_query(session, "top_issue_tags", **_params(w, branch_code, limit=limit))
    catalog = issue_catalog()
    for r in rows:
        it = catalog.get(r["issue_tag"])
        r["label_en"] = it.label_en if it else r["issue_tag"].replace("_", " ").capitalize()
        r["label_ar"] = it.label_ar if it else None
    return {
        "as_of": w.as_of.isoformat(),
        "window_days": w.window_days,
        "branch_code": branch_code,
        "current_period": w.periods()["current"],
        "prior_period": w.periods()["prior"],
        "themes": rows,
    }


async def branches(session: AsyncSession, w: Window, branch_code: str | None) -> dict[str, Any]:
    rows = await run_query(session, "branch_hotspots", **_params(w, branch_code))
    return {
        "as_of": w.as_of.isoformat(),
        "window_days": w.window_days,
        "current_period": w.periods()["current"],
        "prior_period": w.periods()["prior"],
        "branches": rows,
    }


# ───────────────────────────── brief snapshot ─────────────────────────────
async def metrics_snapshot(session: AsyncSession, w: Window, theme_limit: int = 6) -> dict[str, Any]:
    """The ONLY data the executive-brief LLM sees. Keyed dicts so evidence keys read naturally,
    e.g. `kpis.sla_compliance_rate_pct`, `top_issues.late_delivery`, `branch_hotspots.ALX-02`."""
    ov = await overview(session, w, None)
    th = await themes(session, w, None, theme_limit)
    br = await branches(session, w, None)
    sla = dict((await session.execute(select(SlaPolicy.priority, SlaPolicy.resolution_hours))).all())

    def strip(d: dict[str, Any], *drop: str) -> dict[str, Any]:
        return {k: v for k, v in d.items() if k not in drop}

    return {
        "period": {
            "window_days": w.window_days,
            "current_label": w.labels()["current"],
            "prior_label": w.labels()["prior"],
        },
        "kpis": ov["kpis"],
        "by_category": {r["category"]: strip(r, "category") for r in ov["by_category"]},
        "by_priority": {r["priority"]: strip(r, "priority") for r in ov["by_priority"]},
        "top_issues": {
            r["issue_tag"]: {
                **strip(r, "issue_tag", "sample_summaries_localized", "label_ar"),
                "top_branches": {b["branch_code"]: b["count"] for b in r["top_branches"]},
            }
            for r in th["themes"]
        },
        "branch_hotspots": {r["branch_code"]: strip(r, "branch_code") for r in br["branches"]},
        "sla_risk": ov["sla_risk"],
        "sla_policy_hours": sla,
    }
