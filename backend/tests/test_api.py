"""HTTP-level tests against a real PostgreSQL (TEST_DATABASE_URL)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
import pytest_asyncio

from tests.conftest import requires_db, reset_database, session_loop

pytestmark = [requires_db, session_loop]

AR_EGYPTIAN = (
    "الطلب بتاعي رقم ORD-551203 متأخر 5 أيام والمندوب مش بيرد عليا، ودي تالت مرة أكلمكم! عايز حل النهارده"
)
EN_OUTAGE = (
    "URGENT: Internet completely down in Nasr City since 9am. All my neighbours in the building have no "
    "connection either. Account ACC-4471920."
)


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def client():
    reset_database()
    from app.db.session import get_sessionmaker
    from app.main import app
    from app.seed import build_dataset, persist_dataset

    async with get_sessionmaker()() as s, s.begin():
        await persist_dataset(s, build_dataset(seed=42))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        c.app = app  # type: ignore[attr-defined]
        yield c
    app.dependency_overrides.clear()


async def ingest(client, **body):
    headers = body.pop("headers", {})
    body.setdefault("channel", "web")
    return await client.post("/api/tickets/ingest", json=body, headers=headers)


# ───────────────────────────── ingestion ─────────────────────────────
async def test_ingest_arabic_egyptian(client):
    r = await ingest(
        client,
        text=AR_EGYPTIAN,
        channel="whatsapp",
        branch_code="alx-02",
        customer={"name": "أحمد سمير", "phone": "+20 100 123 4567", "external_ref": "CUST-90001"},
    )
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["ticket_number"].startswith("TKT-") and d["status"] == "open" and d["language"] == "ar"
    t = d["triage"]
    assert (t["source"], t["category"], t["priority"], t["sentiment"]) == (
        "mock",
        "Delivery/Logistics",
        "High",
        "Very Negative",
    )
    assert t["entities"]["order_or_reference_id"] == "ORD-551203"
    assert "أحمد" in t["suggested_reply"] and "ORD-551203" in t["short_summary"]
    assert d["branch"]["code"] == "ALX-02" and d["customer"]["phone"] == "+201001234567"
    assert d["sla"]["policy_resolution_hours"] == 8 and d["escalation"]["triggered"] is False
    created = datetime.fromisoformat(d["created_at"])
    assert datetime.fromisoformat(d["sla"]["sla_deadline"]) - created == timedelta(hours=8)

    detail = (await client.get(f"/api/tickets/{d['ticket_number']}")).json()
    assert [e["event_type"] for e in detail["events"]] == ["created", "triaged"]
    assert [(c["provider"], c["status"]) for c in detail["llm_calls"]] == [("mock", "success")]


async def test_customer_upsert_matches_by_normalized_phone(client):
    a = (
        await ingest(client, text="My SIM is still not activated", customer={"phone": "+966 55 123 4567"})
    ).json()
    b = (
        await ingest(
            client,
            text="Still no service on my new SIM",
            customer={"phone": "00966551234567", "name": "Faisal"},
        )
    ).json()
    assert a["customer"]["id"] == b["customer"]["id"]
    assert b["customer"]["name"] == "Faisal"  # blank field filled on second contact


async def test_critical_outage_escalates(client):
    r = await ingest(
        client,
        text=EN_OUTAGE,
        channel="email",
        branch_code="CAI-01",
        customer={"name": "Karim Hassan", "email": "Karim.Hassan@example.com"},
    )
    assert r.status_code == 201
    d = r.json()
    assert d["triage"]["priority"] == "Critical" and d["sla"]["policy_resolution_hours"] == 4
    esc = d["escalation"]
    assert esc["triggered"] and esc["notification_id"]
    notes = await client.get(
        "/api/notifications", params={"type": "critical_escalation", "ticket_id": d["id"]}
    )
    items = notes.json()["items"]
    assert len(items) == 1 and items[0]["payload"]["branch_code"] == "CAI-01"
    assert items[0]["status"] in ("pending", "sent")  # background dispatch may already have delivered it
    events = [e["event_type"] for e in (await client.get(f"/api/tickets/{d['id']}")).json()["events"]]
    assert events == ["created", "triaged", "escalated"]


async def test_idempotency_conflict(client):
    h = {"Idempotency-Key": "n8n-msg-42"}
    first = await ingest(client, text="Router keeps restarting", headers=h)
    dup = await ingest(client, text="Router keeps restarting", headers=h)
    assert first.status_code == 201 and dup.status_code == 409
    err = dup.json()["error"]
    assert (
        err["code"] == "IDEMPOTENCY_CONFLICT" and err["details"]["existing_ticket_id"] == first.json()["id"]
    )
    assert err["request_id"] and dup.headers["X-Request-ID"] == err["request_id"]


@pytest.mark.parametrize(
    "body, code",
    [
        ({"text": "hello there", "channel": "sms"}, "VALIDATION_ERROR"),
        ({"text": "hi", "channel": "web"}, "VALIDATION_ERROR"),
        ({"text": "router broken", "channel": "web", "branch_code": "XXX-99"}, "UNKNOWN_BRANCH"),
        (
            {
                "text": "router broken",
                "channel": "web",
                "received_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
            },
            "INVALID_RECEIVED_AT",
        ),
        (
            {"text": "router broken", "channel": "web", "priority": "Critical"},
            "VALIDATION_ERROR",
        ),  # no extras
    ],
)
async def test_ingest_validation(client, body, code):
    r = await client.post("/api/tickets/ingest", json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == code
    if code == "UNKNOWN_BRANCH":
        assert "ALX-02" in r.json()["error"]["details"]["valid_branch_codes"]


async def test_llm_failure_falls_back_then_retriage(client):
    from app.api.deps import get_triage_service
    from app.llm.base import LLMAPIError
    from app.services.triage_service import TriageService

    class Down:
        provider, model = "anthropic", "claude-test"

        async def structured_call(self, request, schema):
            raise LLMAPIError("503 upstream unavailable")

    app = client.app
    app.dependency_overrides[get_triage_service] = lambda: TriageService(Down())
    try:
        r = await ingest(client, text="I was charged EGP 450 twice for my bill", branch_code="GIZ-01")
    finally:
        app.dependency_overrides.pop(get_triage_service)
    assert r.status_code == 201  # never a 5xx because of the LLM
    d = r.json()
    assert d["triage"]["source"] == "rules_fallback" and d["triage"]["requires_human_review"] is True
    assert d["triage"]["category"] == "Billing"

    rt = await client.post(f"/api/tickets/{d['ticket_number']}/retriage")
    assert rt.status_code == 200
    out = rt.json()
    assert out["triage"]["source"] == "mock"
    assert out["changes"]["triage_source"] == {"from": "rules_fallback", "to": "mock"}
    detail = (await client.get(f"/api/tickets/{d['id']}")).json()
    assert detail["events"][-1]["event_type"] == "retriaged"
    assert [c["status"] for c in detail["llm_calls"]] == ["api_error", "success"]


# ───────────────────────────── lifecycle ─────────────────────────────
async def test_status_lifecycle(client):
    tid = (await ingest(client, text="The app login keeps failing, OTP never arrives")).json()["id"]

    async def patch(status, **kw):
        return await client.patch(f"/api/tickets/{tid}/status", json={"status": status, **kw})

    r = await patch("in_progress", actor="agent.mona", note="Investigating")
    assert (
        r.status_code == 200
        and r.json()["sla"]["first_response_at"]
        and r.json()["sla"]["resolution_hours"] is None
    )
    assert (await patch("in_progress")).status_code == 200  # idempotent no-op
    r = await patch("resolved")
    sla = r.json()["sla"]
    assert r.json()["status"] == "resolved" and sla["resolved_at"] and sla["sla_met"] is True
    assert sla["resolution_hours"] is not None and sla["resolution_hours"] >= 0

    bad = await patch("open")
    assert bad.status_code == 409 and bad.json()["error"]["details"]["allowed"] == ["closed", "in_progress"]
    r = await patch("in_progress", note="Customer says it's back")  # reopen clears resolution
    assert r.json()["sla"]["resolved_at"] is None and r.json()["sla"]["sla_met"] is None
    assert (await patch("resolved")).status_code == 200
    assert (await patch("closed")).status_code == 200
    assert (await patch("in_progress")).status_code == 409  # closed is terminal

    events = (await client.get(f"/api/tickets/{tid}")).json()["events"]
    transitions = [(e["from_status"], e["to_status"]) for e in events if e["event_type"] == "status_changed"]
    assert transitions == [
        ("open", "in_progress"),
        ("in_progress", "resolved"),
        ("resolved", "in_progress"),
        ("in_progress", "resolved"),
        ("resolved", "closed"),
    ]


async def test_late_resolution_records_breach(client):
    received = (datetime.now(UTC) - timedelta(hours=10)).isoformat()
    d = (await ingest(client, text=EN_OUTAGE, branch_code="CAI-01", received_at=received)).json()
    assert d["triage"]["priority"] == "Critical" and d["sla"]["is_breached"] is True  # 4h SLA, 10h old
    r = await client.patch(f"/api/tickets/{d['id']}/status", json={"status": "resolved"})
    sla = r.json()["sla"]
    assert sla["sla_met"] is False and sla["sla_breached_at"] and sla["resolution_hours"] >= 10
    notes = (await client.get("/api/notifications", params={"ticket_id": d["id"]})).json()["items"]
    assert {n["type"] for n in notes} == {"critical_escalation", "sla_breach"}


# ───────────────────────────── reads ─────────────────────────────
async def test_list_filters_and_cursor(client):
    page1 = (await client.get("/api/tickets", params={"limit": 10})).json()
    page2 = (await client.get("/api/tickets", params={"limit": 10, "cursor": page1["next_cursor"]})).json()
    ids1, ids2 = {t["id"] for t in page1["items"]}, {t["id"] for t in page2["items"]}
    assert page1["count"] == 10 and page1["next_cursor"] and not ids1 & ids2
    assert page1["items"][-1]["created_at"] >= page2["items"][0]["created_at"]

    alx = (await client.get("/api/tickets", params={"branch_code": "alx-02", "limit": 100})).json()["items"]
    assert alx and all(t["branch_code"] == "ALX-02" for t in alx)
    multi = (await client.get("/api/tickets", params=[("priority", "Critical"), ("priority", "High")])).json()
    assert {t["priority"] for t in multi["items"]} <= {"Critical", "High"}
    breached = (await client.get("/api/tickets", params={"breached": "true", "limit": 100})).json()["items"]
    assert breached and all(t["is_breached"] for t in breached)
    found = (await client.get("/api/tickets", params={"q": "ORD-551203"})).json()["items"]
    assert len(found) == 1
    assert (await client.get("/api/tickets", params={"cursor": "garbage!!"})).json()["error"][
        "code"
    ] == "INVALID_CURSOR"


async def test_recent_feed_and_detail_lookup(client):
    crit = (await client.get("/api/tickets/recent", params={"critical_only": "true"})).json()["items"]
    assert crit and all(t["priority"] == "Critical" for t in crit)
    times = [t["created_at"] for t in crit]
    assert times == sorted(times, reverse=True)
    by_uuid = (await client.get(f"/api/tickets/{crit[0]['id']}")).json()
    by_number = (await client.get(f"/api/tickets/{crit[0]['ticket_number'].lower()}")).json()
    assert by_uuid["id"] == by_number["id"]
    missing = await client.get("/api/tickets/TKT-999999")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "NOT_FOUND"


async def test_api_key_enforced_when_configured(client):
    from app.config import Settings, get_settings

    app = client.app
    app.dependency_overrides[get_settings] = lambda: Settings(api_key="s3cret")
    try:
        denied = await ingest(client, text="Router keeps restarting")
        wrong = await ingest(client, text="Router keeps restarting", headers={"X-API-Key": "nope"})
        ok = await ingest(client, text="Router keeps restarting", headers={"X-API-Key": "s3cret"})
        read = await client.get("/api/tickets/recent")
    finally:
        app.dependency_overrides.pop(get_settings)
    assert denied.status_code == wrong.status_code == 401
    assert denied.json()["error"]["code"] == "UNAUTHORIZED"
    assert ok.status_code == 201 and read.status_code == 200  # reads stay open


async def test_ready_reports_schema_and_provider(client):
    r = (await client.get("/ready")).json()
    assert r["status"] == "ready" and r["schema_revision"] == "0003" and r["llm_provider"] == "mock"
