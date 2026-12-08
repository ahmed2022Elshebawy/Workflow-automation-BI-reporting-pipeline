"""Integration tests against a real PostgreSQL.

Set TEST_DATABASE_URL (asyncpg URL to a *disposable* database) to run, e.g.:
    TEST_DATABASE_URL=postgresql+asyncpg://opsintel:pw@localhost:5432/opsintel_test pytest
The schema is dropped and recreated via Alembic.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.models import Ticket
from app.seed import build_dataset, persist_dataset

TEST_DB = os.getenv("TEST_DATABASE_URL")
pytestmark = [
    pytest.mark.skipif(not TEST_DB, reason="TEST_DATABASE_URL not set"),
    pytest.mark.asyncio(loop_scope="session"),
]
BACKEND = Path(__file__).resolve().parents[1]


def _alembic(*args: str) -> None:
    env = {**os.environ, "DATABASE_URL": TEST_DB or ""}
    subprocess.run(
        [sys.executable, "-m", "alembic", *args], cwd=BACKEND, env=env, check=True, capture_output=True
    )


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def engine():
    _alembic("downgrade", "base")
    _alembic("upgrade", "head")
    eng = create_async_engine(TEST_DB)  # type: ignore[arg-type]
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def seeded(engine):
    async with AsyncSession(engine) as s, s.begin():
        assert await persist_dataset(s, build_dataset(seed=42)) is True
    return engine


async def test_reference_data_from_migration(engine):
    async with engine.connect() as c:
        sla = dict((await c.execute(text("SELECT priority, resolution_hours FROM sla_policies"))).all())
        depts = (await c.execute(text("SELECT count(*) FROM departments"))).scalar_one()
    assert sla == {"Critical": 4, "High": 8, "Medium": 24, "Low": 72}
    assert depts == 5


async def test_seed_counts_and_idempotency(seeded):
    async with AsyncSession(seeded) as s:
        assert (await s.execute(text("SELECT count(*) FROM tickets"))).scalar_one() == 80
        assert (await s.execute(text("SELECT count(*) FROM branches"))).scalar_one() == 6
    async with AsyncSession(seeded) as s, s.begin():
        assert await persist_dataset(s, build_dataset(seed=42)) is False  # skipped
    async with AsyncSession(seeded) as s:
        assert (await s.execute(text("SELECT count(*) FROM tickets"))).scalar_one() == 80


async def test_generated_columns(seeded):
    async with AsyncSession(seeded) as s:
        rows = (await s.execute(select(Ticket).where(Ticket.resolved_at.is_not(None)))).scalars().all()
    assert rows
    for t in rows:
        expected = (t.resolved_at - t.created_at).total_seconds() / 3600
        assert abs(float(t.resolution_hours) - expected) < 0.01
        assert t.sla_met == (t.resolved_at <= t.sla_deadline)


async def test_ticket_number_sequence_continues(seeded):
    async with AsyncSession(seeded) as s:
        nxt = (await s.execute(text("SELECT nextval('ticket_number_seq')"))).scalar_one()
    assert nxt == 1081


@pytest.mark.parametrize(
    "overrides",
    [
        {"category": "Hardware"},  # not an allowed enum
        {"status": "resolved"},  # resolved without resolved_at
        {"priority": "Urgent"},  # FK to sla_policies
        {"issue_tag": "Late Delivery"},  # format check
        {"channel": "sms"},
    ],
)
async def test_constraints_reject_bad_rows(seeded, overrides):
    now = datetime.now(UTC)
    row = dict(
        channel="web",
        raw_text="test ticket text",
        language="en",
        category="General",
        priority="Low",
        sentiment="Neutral",
        issue_tag="plan_inquiry",
        department_code="CUSTOMER_CARE",
        short_summary_en="x" * 12,
        short_summary_localized="x" * 12,
        triage_source="manual",
        status="open",
        created_at=now,
        sla_deadline=now + timedelta(hours=72),
    )
    row.update(overrides)
    async with AsyncSession(seeded) as s:
        with pytest.raises(IntegrityError):
            async with s.begin():
                s.add(Ticket(**row))
