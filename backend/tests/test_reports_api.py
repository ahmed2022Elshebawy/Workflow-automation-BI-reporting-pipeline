"""HTTP tests for /api/analytics/* and /api/reports/* (PostgreSQL, mock LLM → template briefs)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest_asyncio

from tests.conftest import requires_db, reset_database, session_loop

pytestmark = [requires_db, session_loop]

AS_OF = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def client():
    reset_database()
    from app.db.session import get_sessionmaker
    from app.main import app
    from app.seed import build_dataset, persist_dataset

    async with get_sessionmaker()() as s, s.begin():
        await persist_dataset(s, build_dataset(now=AS_OF, seed=42))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        c.app = app  # type: ignore[attr-defined]
        yield c
    app.dependency_overrides.clear()


P = {"as_of": AS_OF.isoformat()}


async def test_overview_matches_sql_engine(client):
    from app.analytics.queries import run_query
    from app.db.session import get_sessionmaker

    r = await client.get("/api/analytics/overview", params=P)
    assert r.status_code == 200, r.text
    d = r.json()
    async with get_sessionmaker()() as s:
        kpis = {
            x.pop("metric"): x
            for x in await run_query(s, "kpi_window", as_of=AS_OF, window_days=7, branch_code=None)
        }
    assert d["kpis"] == kpis  # API is a pure pass-through of SQL results
    assert d["current_period"] == {"start": "2026-11-22T12:00:00+00:00", "end": "2026-11-29T12:00:00+00:00"}
    assert d["kpis"]["total_tickets"]["current"] == 46 and d["kpis"]["total_tickets"]["prior"] == 34
    assert [c["category"] for c in d["by_category"]][0] == "Delivery/Logistics"
    assert [p["priority"] for p in d["by_priority"]] == ["Critical", "High", "Medium", "Low"]
    assert d["status_snapshot"]["total"] == 80
    assert set(d["sla_risk"]) >= {"open_breached", "due_next_4h"}


async def test_overview_branch_filter_and_validation(client):
    alx = (await client.get("/api/analytics/overview", params={**P, "branch_code": "alx-02"})).json()
    assert alx["branch_code"] == "ALX-02"
    assert alx["kpis"]["total_tickets"]["current"] < 46
    bad = await client.get("/api/analytics/overview", params={"branch_code": "NOPE-1"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "UNKNOWN_BRANCH"
    assert (await client.get("/api/analytics/overview", params={"window_days": 0})).status_code == 422
    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    err = (await client.get("/api/analytics/overview", params={"as_of": future})).json()["error"]
    assert err["code"] == "INVALID_AS_OF"


async def test_themes_highlight_story(client):
    d = (await client.get("/api/analytics/themes", params={**P, "limit": 3})).json()
    assert len(d["themes"]) == 3
    by_tag = {t["issue_tag"]: t for t in d["themes"]}
    late = by_tag["late_delivery"]
    assert late["top_branches"][0]["branch_code"] == "ALX-02" and late["label_ar"] == "تأخر التوصيل"
    assert late["sample_summaries"] and late["current"] > late["prior"]
    outage = (await client.get("/api/analytics/themes", params={**P, "limit": 20})).json()["themes"]
    fiber = next(t for t in outage if t["issue_tag"] == "fiber_outage")
    assert fiber["top_branches"][0]["branch_code"] == "CAI-01"


async def test_branches_endpoint(client):
    rows = (await client.get("/api/analytics/branches", params=P)).json()["branches"]
    assert len(rows) == 6 and rows[0]["current"] >= rows[-1]["current"]
    alx = next(b for b in rows if b["branch_code"] == "ALX-02")
    assert alx["branch_name"] == "Smouha" and alx["wow_change_pct"] is not None


async def test_brief_lifecycle(client):
    created = await client.post("/api/reports/executive-brief", json={"as_of": P["as_of"]})
    assert created.status_code == 201, created.text
    b = created.json()
    assert b["source"] == "template_fallback" and b["grounding"] == {"passed": True, "issues": []}
    assert b["cached"] is False and len(b["brief"]["recommended_actions"]) == 3
    assert [a["rank"] for a in b["brief"]["recommended_actions"]] == [1, 2, 3]
    assert "ALX-02" in str(b["brief"]) and "CAI-01" in str(b["brief"])  # the seeded story surfaces
    assert b["metrics_snapshot"]["kpis"]["total_tickets"]["current"] == 46

    again = await client.post("/api/reports/executive-brief", json={"as_of": P["as_of"]})
    assert again.status_code == 200 and again.json()["cached"] is True and again.json()["id"] == b["id"]
    forced = await client.post(
        "/api/reports/executive-brief", json={"as_of": P["as_of"], "force_regenerate": True}
    )
    assert forced.status_code == 201 and forced.json()["id"] != b["id"]

    latest = (await client.get("/api/reports/executive-brief/latest")).json()
    assert latest["id"] == forced.json()["id"]
    one = (await client.get(f"/api/reports/executive-briefs/{b['id']}")).json()
    assert one["brief"] == b["brief"]

    page1 = (await client.get("/api/reports/executive-briefs", params={"limit": 1})).json()
    page2 = (
        await client.get("/api/reports/executive-briefs", params={"limit": 1, "cursor": page1["next_cursor"]})
    ).json()
    assert page1["items"][0]["id"] == forced.json()["id"] and page2["items"][0]["id"] == b["id"]
    assert page1["items"][0]["headline"] == forced.json()["brief"]["headline"]

    notes = (await client.get("/api/notifications", params={"type": "brief_ready"})).json()["items"]
    assert len(notes) == 2 and {n["payload"]["brief_id"] for n in notes} == {b["id"], forced.json()["id"]}


async def test_brief_validation_auth_and_404(client):
    from app.config import Settings, get_settings

    assert (await client.post("/api/reports/executive-brief", json={"window_days": 0})).status_code == 422
    assert (await client.post("/api/reports/executive-brief", json={"foo": 1})).status_code == 422
    missing = await client.get("/api/reports/executive-briefs/00000000-0000-0000-0000-000000000000")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "NOT_FOUND"

    client.app.dependency_overrides[get_settings] = lambda: Settings(api_key="k")
    try:
        denied = await client.post("/api/reports/executive-brief", json={})
        reads = await client.get("/api/analytics/overview")
    finally:
        client.app.dependency_overrides.pop(get_settings)
    assert denied.status_code == 401 and reads.status_code == 200


async def test_brief_for_an_empty_window_is_a_clean_422(client):
    r = await client.post(
        "/api/reports/executive-brief", json={"as_of": "2020-01-01T00:00:00Z", "force_regenerate": True}
    )
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "NO_DATA_IN_WINDOW"
