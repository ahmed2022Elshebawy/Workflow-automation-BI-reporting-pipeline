"""Dashboard is served offline-ready at / and /api/meta feeds its header."""

from __future__ import annotations

import re

import httpx
import pytest_asyncio

from tests.conftest import requires_db, reset_database, session_loop

pytestmark = [requires_db, session_loop]


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def client():
    reset_database()
    from app.db.session import get_sessionmaker
    from app.main import app
    from app.seed import build_dataset, persist_dataset

    async with get_sessionmaker()() as s, s.begin():
        await persist_dataset(s, build_dataset(seed=42))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_dashboard_index_and_assets_are_local(client):
    r = await client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    html = r.text
    assert "Executive Operations Command Center" in html
    # No CDN: every script/stylesheet is served by this app.
    assets = re.findall(r'(?:src|href)="(/dashboard/[^"]+)"', html)
    assert {"/dashboard/styles.css", "/dashboard/app.js", "/dashboard/vendor/chart.umd.min.js"} <= set(assets)
    assert not re.search(r'(?:src|href)="https?://', html)
    for path in assets:
        a = await client.get(path)
        assert a.status_code == 200 and len(a.content) > 1000, path


async def test_meta(client):
    d = (await client.get("/api/meta")).json()
    assert d["llm"] == {"provider": "mock", "model": "mock-rules-v1", "mode_label": "Offline Mock"}
    assert [p["priority"] for p in d["sla_policies"]] == ["Critical", "High", "Medium", "Low"]
    assert [p["resolution_hours"] for p in d["sla_policies"]] == [4, 8, 24, 72]
    assert {b["code"] for b in d["branches"]} == {"CAI-01", "GIZ-01", "ALX-02", "RUH-01", "JED-01", "DXB-01"}
    assert d["auth_required"] is False and d["version"]


async def test_brief_history_window_filter(client):
    await client.post("/api/reports/executive-brief", json={"window_days": 14})
    seven = (await client.get("/api/reports/executive-briefs", params={"window_days": 7})).json()
    fourteen = (await client.get("/api/reports/executive-briefs", params={"window_days": 14})).json()
    assert seven["count"] == 0 and fourteen["count"] == 1


async def test_request_id_on_every_response(client):
    r = await client.get("/api/tickets/TKT-000000")
    assert r.status_code == 404 and r.headers["X-Request-ID"] == r.json()["error"]["request_id"]
