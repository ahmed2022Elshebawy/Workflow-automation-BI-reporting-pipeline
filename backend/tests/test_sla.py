"""SLA deadline math (pure) + breach sweeper / outbox (PostgreSQL)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text

from app.services.sla_service import compute_deadline
from tests.conftest import requires_db, reset_database, session_loop


@pytest.mark.parametrize("hours", [4, 8, 24, 72])
def test_compute_deadline(hours):
    created = datetime(2026, 11, 30, 23, 30, tzinfo=UTC)
    assert compute_deadline(created, hours) == created + timedelta(hours=hours)


def test_compute_deadline_requires_tz():
    with pytest.raises(ValueError):
        compute_deadline(datetime(2026, 11, 30, 12, 0), 4)


# ───────────────────────────── DB-backed ─────────────────────────────
@pytest.fixture(scope="module")
def db():
    reset_database()


@requires_db
@session_loop
async def test_sla_terms_from_policy_table(db):
    from app.db.session import get_sessionmaker
    from app.services.sla_service import sla_terms

    created = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
    async with get_sessionmaker()() as s:
        terms = await sla_terms(s, "Critical", created)
    assert terms.resolution_hours == 4 and terms.deadline == created + timedelta(hours=4)


@requires_db
@session_loop
async def test_sweeper_flags_overdue_tickets_once(db):
    from app.db.session import get_sessionmaker
    from app.models import Notification, Ticket, TicketEvent
    from app.services.sla_service import sweep_breaches

    now = datetime.now(UTC)
    sm = get_sessionmaker()
    async with sm() as s, s.begin():
        overdue = Ticket(
            channel="web",
            raw_text="router keeps restarting",
            language="en",
            category="Technical",
            priority="High",
            sentiment="Negative",
            issue_tag="router_fault",
            department_code="TECHNICAL_SUPPORT",
            short_summary_en="Router restarts",
            short_summary_localized="Router restarts",
            triage_source="manual",
            status="open",
            created_at=now - timedelta(hours=10),
            sla_deadline=now - timedelta(hours=2),
        )
        fresh = Ticket(
            channel="web",
            raw_text="plan question",
            language="en",
            category="General",
            priority="Low",
            sentiment="Neutral",
            issue_tag="plan_inquiry",
            department_code="CUSTOMER_CARE",
            short_summary_en="Plan question",
            short_summary_localized="Plan question",
            triage_source="manual",
            status="open",
            created_at=now,
            sla_deadline=now + timedelta(hours=72),
        )
        s.add_all([overdue, fresh])
        await s.flush()
        overdue_id, fresh_id, overdue_no = overdue.id, fresh.id, overdue.ticket_number

    async with sm() as s, s.begin():
        first = await sweep_breaches(s, now=now)
    async with sm() as s, s.begin():
        second = await sweep_breaches(s, now=now)

    assert overdue_no in first and overdue_no not in second  # idempotent
    async with sm() as s:
        t = await s.get(Ticket, overdue_id)
        f = await s.get(Ticket, fresh_id)
        assert t.sla_breached_at is not None and f.sla_breached_at is None
        n = (
            await s.execute(
                select(func.count())
                .select_from(Notification)
                .where(Notification.ticket_id == overdue_id, Notification.type == "sla_breach")
            )
        ).scalar_one()
        ev = (
            await s.execute(
                select(func.count())
                .select_from(TicketEvent)
                .where(TicketEvent.ticket_id == overdue_id, TicketEvent.event_type == "sla_breached")
            )
        ).scalar_one()
    assert (n, ev) == (1, 1)


@requires_db
@session_loop
async def test_dispatcher_sends_retries_and_fails(db):
    import httpx

    from app.config import get_settings
    from app.db.session import get_sessionmaker
    from app.models import Notification
    from app.services.notification_dispatcher import NotificationDispatcher

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(500)

    sm = get_sessionmaker()
    async with sm() as s, s.begin():
        await s.execute(text("UPDATE notifications SET status='sent' WHERE status='pending'"))
        hook = Notification(
            type="brief_ready",
            target="webhook",
            destination="https://hooks.example.com/x",
            payload={"k": 1},
            status="pending",
        )
        logged = Notification(type="brief_ready", target="log", payload={"k": 2}, status="pending")
        s.add_all([hook, logged])
        await s.flush()
        hook_id, log_id = hook.id, logged.id

    settings = get_settings().model_copy(update={"notification_max_attempts": 2})
    dispatcher = NotificationDispatcher(
        settings, http=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    async with sm() as s, s.begin():
        stats = await dispatcher.dispatch_pending(s)
    assert (stats.sent, stats.retried) == (1, 1)

    async with sm() as s, s.begin():  # make the retry due, then exhaust attempts
        await s.execute(
            text("UPDATE notifications SET created_at = now() - interval '1 hour' WHERE id=:i"),
            {"i": hook_id},
        )
    async with sm() as s, s.begin():
        stats = await dispatcher.dispatch_pending(s)
    assert stats.failed == 1 and calls["n"] == 2

    async with sm() as s:
        h, lg = await s.get(Notification, hook_id), await s.get(Notification, log_id)
    assert (h.status, h.attempts, lg.status) == ("failed", 2, "sent") and "HTTPStatusError" in h.last_error
