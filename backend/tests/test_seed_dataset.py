"""Pure unit tests for the seed generator — no database required."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest

from app.schemas.enums import Category, Channel, Department, Priority, Sentiment, TicketStatus
from app.seed import SLA_RESOLUTION_HOURS, WEEK_PLAN, build_dataset

NOW = datetime(2026, 11, 29, 18, 0, tzinfo=UTC)
ARABIC = re.compile(r"[؀-ۿ]")


@pytest.fixture(scope="module")
def ds():
    return build_dataset(now=NOW, seed=42)


def test_deterministic():
    a, b = build_dataset(now=NOW, seed=42), build_dataset(now=NOW, seed=42)
    assert [t.raw_text for t in a.tickets] == [t.raw_text for t in b.tickets]
    assert [t.id for t in a.tickets] == [t.id for t in b.tickets]


def test_volume_and_window(ds):
    assert len(ds.tickets) == sum(sum(p.values()) for p in WEEK_PLAN.values()) == 80
    for t in ds.tickets:
        assert NOW - timedelta(days=14) <= t.created_at < NOW
        assert (t.week == 0) == (t.created_at >= NOW - timedelta(days=7))


def test_enum_values_are_canonical(ds):
    for t in ds.tickets:
        assert t.category in {c.value for c in Category}
        assert t.priority in {p.value for p in Priority}
        assert t.sentiment in {s.value for s in Sentiment}
        assert t.department_code in {d.value for d in Department}
        assert t.channel in {c.value for c in Channel}
        assert t.status in {s.value for s in TicketStatus}
        assert re.fullmatch(r"[a-z][a-z0-9_]{2,39}", t.issue_tag)


def test_bilingual(ds):
    ar = [t for t in ds.tickets if t.language == "ar"]
    assert 0.25 <= len(ar) / len(ds.tickets) <= 0.45
    for t in ar:
        assert ARABIC.search(t.raw_text)
        assert ARABIC.search(t.short_summary_localized)
        assert ARABIC.search(t.suggested_reply)
        assert not ARABIC.search(t.short_summary_en), "English summary must stay English"
    for t in ds.tickets:
        assert "{" not in t.raw_text and "{" not in t.suggested_reply, "unfilled placeholder"


def test_lifecycle_invariants(ds):
    for t in ds.tickets:
        assert t.sla_deadline == t.created_at + timedelta(hours=SLA_RESOLUTION_HOURS[t.priority])
        resolved = t.status in ("resolved", "closed")
        assert resolved == (t.resolved_at is not None)
        if t.resolved_at:
            assert t.created_at <= t.resolved_at <= NOW
        if t.first_response_at:
            assert t.created_at <= t.first_response_at <= NOW
        # Breach flag must agree with the timestamps.
        late = t.sla_deadline <= NOW and (t.resolved_at is None or t.resolved_at > t.sla_deadline)
        assert t.breached == late
        times = [e.created_at for e in t.events]
        assert times == sorted(times) and times[-1] <= NOW + timedelta(minutes=1)


def test_story_signals(ds):
    """The week-over-week narrative the executive brief is expected to surface."""
    cur = [t for t in ds.tickets if t.week == 0]
    prev = [t for t in ds.tickets if t.week == 1]
    deliv = Category.DELIVERY_LOGISTICS.value
    assert sum(t.category == deliv for t in cur) > 2 * sum(t.category == deliv for t in prev)
    assert sum(t.category == "Billing" for t in prev) > 2 * sum(t.category == "Billing" for t in cur)
    assert sum(t.breached for t in cur) > sum(t.breached for t in prev)
    outages = [t for t in cur if t.issue_tag == "fiber_outage"]
    assert outages and all(t.priority == "Critical" for t in outages)
    assert 8 <= sum(t.breached for t in ds.tickets) <= 18


def test_critical_and_breach_notifications(ds):
    for t in ds.tickets:
        types = [n.type for n in t.notifications]
        assert ("critical_escalation" in types) == (t.priority == "Critical")
        assert ("sla_breach" in types) == t.breached
        assert len(types) == len(set(types))  # matches uq_notification_per_ticket


def test_ticket_numbers_follow_creation_order(ds):
    nums = [int(t.ticket_number.split("-")[1]) for t in ds.tickets]
    assert nums == list(range(1001, 1001 + len(ds.tickets)))
    assert [t.created_at for t in ds.tickets] == sorted(t.created_at for t in ds.tickets)
