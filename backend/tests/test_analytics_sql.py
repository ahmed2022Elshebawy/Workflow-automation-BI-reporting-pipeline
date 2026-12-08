"""Exact-value tests for the SQL analytics engine.

1. A hand-built fixture whose every KPI was computed by hand (see the table in each test).
2. A cross-check on the full 80-ticket seed: SQL results must equal an independent Python
   computation over the generated dataset, digit for digit.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

import pytest_asyncio
from sqlalchemy import text

from tests.conftest import requires_db, reset_database, session_loop

pytestmark = [requires_db, session_loop]

AS_OF = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
SLA_H = {"Critical": 4, "High": 8, "Medium": 24, "Low": 72}


def d(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC)


# key: (category, priority, branch, issue_tag, created, resolved|None, status, needs_review)
FIXTURE = {
    # prior window [11-15 12:00, 11-22 12:00)
    "P1": ("Billing", "High", "CAI-01", "double_charge", d(16, 10), d(16, 14), "closed", False),  # 4h met
    "P2": (
        "Billing",
        "Medium",
        "CAI-01",
        "double_charge",
        d(17, 12),
        d(18, 18),
        "closed",
        False,
    ),  # 30h breach
    "P3": ("Technical", "Low", "CAI-01", "slow_internet", d(20, 9), d(21, 9), "resolved", False),  # 24h met
    "P4": ("Delivery/Logistics", "High", "ALX-02", "late_delivery", d(21, 12), d(23, 12), "resolved", False),
    # current window [11-22 12:00, 11-29 12:00)
    "C1": ("Delivery/Logistics", "High", "ALX-02", "late_delivery", d(23, 10), d(23, 16), "resolved", False),
    "C2": ("Delivery/Logistics", "Medium", "ALX-02", "late_delivery", d(24, 8), d(26, 8), "resolved", False),
    "C3": ("Delivery/Logistics", "Critical", "ALX-02", "courier_unreachable", d(27, 0), None, "open", False),
    "C4": (
        "Technical",
        "Critical",
        "CAI-01",
        "fiber_outage",
        d(28, 10),
        d(28, 15),
        "resolved",
        False,
    ),  # 5h > 4h
    "C5": ("General", "Low", "CAI-01", "plan_inquiry", d(29, 6), None, "in_progress", True),
    # resolved AFTER as_of → must be treated as still open at as_of; deadline 14:00 → due within 4h
    "C6": ("Billing", "High", "CAI-01", "double_charge", d(29, 6), d(29, 13), "resolved", False),
    # old backlog, before both windows, long past its deadline
    "O1": ("Technical", "Low", "CAI-01", "slow_internet", d(10, 0), None, "open", False),
}


INSERT_TICKET = """
    INSERT INTO tickets (ticket_number, channel, branch_id, raw_text, language, category, priority, sentiment,
                         issue_tag, department_code, short_summary_en, short_summary_localized, triage_source,
                         status, created_at, sla_deadline, resolved_at, requires_human_review)
    VALUES (:num, 'web', (SELECT id FROM branches WHERE code = :b), :txt, 'en', :cat, :prio, 'Negative', :tag,
            'CUSTOMER_CARE', :txt, :txt, 'manual', :status, :created, :deadline, :resolved, :review)
"""


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def fixture_db():
    reset_database()
    from app.db.session import get_sessionmaker

    async with get_sessionmaker()() as s, s.begin():
        await s.execute(
            text(
                "INSERT INTO branches (code, name, city, region, country_code, currency) VALUES "
                "('ALX-02','Smouha','Alexandria','North Coast','EG','EGP'),"
                "('CAI-01','Nasr City','Cairo','Greater Cairo','EG','EGP')"
            )
        )
        for key, (cat, prio, branch, tag, created, resolved, status, review) in FIXTURE.items():
            await s.execute(
                text(INSERT_TICKET),
                {
                    "num": f"TKT-{key}",
                    "b": branch,
                    "txt": f"fixture {key}",
                    "cat": cat,
                    "prio": prio,
                    "tag": tag,
                    "status": status,
                    "created": created,
                    "deadline": created + timedelta(hours=SLA_H[prio]),
                    "resolved": resolved,
                    "review": review,
                },
            )
    yield


async def q(name: str, **params):
    from app.analytics.queries import run_query
    from app.db.session import get_sessionmaker

    base = {"as_of": AS_OF, "window_days": 7, "branch_code": None}
    base.update(params)
    if name in ("sla_risk", "status_snapshot"):
        base.pop("window_days")
    async with get_sessionmaker()() as s:
        return await run_query(s, name, **base)


# ───────────────────────────── hand-computed expectations ─────────────────────────────
async def test_kpi_window_exact(fixture_db):
    k = {r["metric"]: r for r in await q("kpi_window")}
    # metric:                   current, prior, wow_pct, pp,    direction, assessment
    expected = {
        "total_tickets": (6, 4, 50.0, None, "up", "worsened"),  # C1-C6 vs P1-P4
        "open_backlog": (4, 2, 100.0, None, "up", "worsened"),  # C3,C5,C6,O1 vs P4,O1
        "resolved_tickets": (4, 3, 33.3, None, "up", "improved"),  # P4,C1,C2,C4 vs P1,P2,P3
        "avg_resolution_hours": (26.8, 19.3, 38.9, None, "up", "worsened"),  # (48+6+48+5)/4 vs (4+30+24)/3
        "sla_compliance_rate_pct": (25.0, 50.0, -50.0, -25.0, "down", "worsened"),  # 1/(1+3) vs 2/(2+2)
        "sla_breaches": (3, 2, 50.0, None, "up", "worsened"),  # C2,C3,C4 vs P2,P4
        "critical_tickets": (2, 0, None, None, "up", "worsened"),  # prior 0 → pct null
    }
    for metric, (cur, pri, pct, pp, direction, assessment) in expected.items():
        r = k[metric]
        assert (
            r["current"],
            r["prior"],
            r["wow_change_pct"],
            r["wow_change_pp"],
            r["direction"],
            r["assessment"],
        ) == (cur, pri, pct, pp, direction, assessment), metric


async def test_kpi_branch_filter(fixture_db):
    k = {r["metric"]: r for r in await q("kpi_window", branch_code="ALX-02")}
    assert (k["total_tickets"]["current"], k["total_tickets"]["prior"]) == (3, 1)
    assert k["sla_compliance_rate_pct"]["current"] == 33.3  # C1 met; C2, C3 breached


async def test_past_as_of_ignores_later_facts(fixture_db):
    # As of 11-23 12:00, P4 (resolved 11-23 12:00) was not yet resolved: the resolution is in the future.
    # Window [11-16 12:00, 11-23 12:00): created P2, P3, P4, C1.
    k = {r["metric"]: r for r in await q("kpi_window", as_of=d(23, 12))}
    assert k["total_tickets"]["current"] == 4
    # Resolved inside the window: P1 (11-16 14:00), P2, P3.
    # P4 resolves exactly at as_of → excluded (end-exclusive).
    assert k["resolved_tickets"]["current"] == 3
    assert k["open_backlog"]["current"] == 3  # P4, C1 (resolves at 16:00), O1


async def test_breakdown_category_exact(fixture_db):
    rows = await q("breakdown_category")
    got = [
        (r["category"], r["current"], r["prior"], r["change"], r["wow_change_pct"], r["share_pct"])
        for r in rows
    ]
    assert got == [
        ("Delivery/Logistics", 3, 1, 2, 200.0, 50.0),
        ("Technical", 1, 1, 0, 0.0, 16.7),
        ("Billing", 1, 2, -1, -50.0, 16.7),
        ("General", 1, 0, 1, None, 16.7),
        ("Operations", 0, 0, 0, None, 0.0),
    ]


async def test_breakdown_priority_exact(fixture_db):
    rows = await q("breakdown_priority")
    assert [(r["priority"], r["current"], r["prior"]) for r in rows] == [
        ("Critical", 2, 0),
        ("High", 2, 2),
        ("Medium", 1, 1),
        ("Low", 1, 1),
    ]


async def test_top_issue_tags_exact(fixture_db):
    rows = await q("top_issue_tags", limit=10)
    assert [(r["issue_tag"], r["current"], r["prior"], r["change"]) for r in rows] == [
        ("late_delivery", 2, 1, 1),
        ("courier_unreachable", 1, 0, 1),
        ("fiber_outage", 1, 0, 1),
        ("plan_inquiry", 1, 0, 1),
        ("double_charge", 1, 2, -1),
        ("slow_internet", 0, 1, -1),
    ]
    late = rows[0]
    assert late["wow_change_pct"] == 100.0 and late["share_pct"] == 33.3
    assert late["top_branches"] == [{"branch_code": "ALX-02", "count": 2}]
    assert late["sample_summaries"] == ["fixture C2", "fixture C1"]  # most recent first
    assert len(await q("top_issue_tags", limit=2)) == 2


async def test_branch_hotspots_exact(fixture_db):
    rows = {r["branch_code"]: r for r in await q("branch_hotspots")}
    alx, cai = rows["ALX-02"], rows["CAI-01"]
    assert (alx["current"], alx["prior"], alx["wow_change_pct"], alx["critical_current"]) == (3, 1, 200.0, 1)
    assert (
        alx["sla_breaches"],
        alx["sla_compliance_rate_pct"],
        alx["open_backlog"],
        alx["open_breached"],
    ) == (2, 33.3, 1, 1)
    assert (alx["top_issue_tag"], alx["top_issue_tag_count"]) == ("late_delivery", 2)
    assert (cai["current"], cai["prior"], cai["wow_change_pct"]) == (3, 3, 0.0)
    assert (
        cai["sla_breaches"],
        cai["sla_compliance_rate_pct"],
        cai["open_backlog"],
        cai["open_breached"],
    ) == (1, 0.0, 3, 1)
    assert list(rows) == ["ALX-02", "CAI-01"]  # volume tie → branch code order


async def test_sla_risk_exact(fixture_db):
    r = (await q("sla_risk"))[0]
    assert r == {
        "open_tickets": 4,  # C3, C5, C6 (resolved after as_of), O1
        "open_breached": 2,  # C3, O1
        "due_next_4h": 1,  # C6 (deadline 14:00)
        "open_critical": 1,  # C3
        "open_critical_breached": 1,
        "open_needing_review": 1,  # C5
        "oldest_open_hours": 468.0,  # O1: 19.5 days
    }


async def test_status_snapshot_exact(fixture_db):
    r = (await q("status_snapshot"))[0]
    assert r == {
        "open": 2,
        "in_progress": 1,
        "resolved": 6,
        "closed": 2,
        "total": 11,
        "unresolved_at_as_of": 4,
        "resolved_by_as_of": 7,
    }


# ───────────────────────────── seed cross-check ─────────────────────────────
def _r1(x: Decimal) -> float:
    return float(x.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _hours(td: timedelta) -> Decimal:
    secs = Decimal(td.days * 86400 + td.seconds) + Decimal(td.microseconds) / Decimal(10**6)
    return (secs / Decimal(3600)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)  # numeric(10,2)


async def test_kpis_match_independent_python_on_seed():
    reset_database()
    from app.db.session import get_sessionmaker
    from app.seed import build_dataset, persist_dataset

    ds = build_dataset(now=AS_OF, seed=42)
    async with get_sessionmaker()() as s, s.begin():
        await persist_dataset(s, ds)

    cur_s, pri_s = AS_OF - timedelta(days=7), AS_OF - timedelta(days=14)

    def window(start, end):
        made = [t for t in ds.tickets if start <= t.created_at < end]
        resolved = [t for t in ds.tickets if t.resolved_at and start <= t.resolved_at < end]
        met = sum(1 for t in made if t.resolved_at and t.resolved_at <= t.sla_deadline)
        breached = sum(
            1
            for t in made
            if (t.resolved_at and t.resolved_at > t.sla_deadline)
            or (t.resolved_at is None and t.sla_deadline < AS_OF)
        )
        hrs = [_hours(t.resolved_at - t.created_at) for t in resolved]
        return {
            "total_tickets": len(made),
            "resolved_tickets": len(resolved),
            "avg_resolution_hours": _r1(sum(hrs) / len(hrs)) if hrs else None,
            "sla_compliance_rate_pct": _r1(Decimal(100) * met / (met + breached)) if met + breached else None,
            "sla_breaches": breached,
            "critical_tickets": sum(t.priority == "Critical" for t in made),
            "open_backlog": sum(
                1
                for t in ds.tickets
                if t.created_at < end and (t.resolved_at is None or t.resolved_at >= end)
            ),
        }

    cur, pri = window(cur_s, AS_OF), window(pri_s, cur_s)
    sql = {r["metric"]: r for r in await q("kpi_window")}
    for metric in cur:
        assert sql[metric]["current"] == cur[metric], f"{metric} current"
        assert sql[metric]["prior"] == pri[metric], f"{metric} prior"
        if pri[metric]:
            expected_pct = _r1(
                (Decimal(str(cur[metric])) - Decimal(str(pri[metric]))) / Decimal(str(pri[metric])) * 100
            )
            assert sql[metric]["wow_change_pct"] == expected_pct, f"{metric} wow"
    pp = _r1(Decimal(str(cur["sla_compliance_rate_pct"])) - Decimal(str(pri["sla_compliance_rate_pct"])))
    assert sql["sla_compliance_rate_pct"]["wow_change_pp"] == pp

    # The seeded story is visible in SQL: delivery surge at ALX-02, Critical outage cluster at CAI-01.
    cats = {r["category"]: r for r in await q("breakdown_category")}
    assert cats["Delivery/Logistics"]["current"] > 2 * cats["Delivery/Logistics"]["prior"]
    assert cats["Billing"]["prior"] > 2 * cats["Billing"]["current"]
    tags = {r["issue_tag"]: r for r in await q("top_issue_tags", limit=20)}
    assert tags["late_delivery"]["top_branches"][0]["branch_code"] == "ALX-02"
    assert tags["fiber_outage"]["top_branches"][0]["branch_code"] == "CAI-01"
