"""Background jobs (APScheduler) with PostgreSQL advisory-lock leader election.

Each job runs inside one transaction holding `pg_try_advisory_xact_lock(<job key>)`. With several
API replicas, exactly one runs each tick; the rest skip. The lock is released at commit/rollback.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.session import get_engine, get_sessionmaker
from app.llm.factory import get_llm_client
from app.logging_config import get_logger
from app.services.notification_dispatcher import NotificationDispatcher
from app.services.sla_service import sweep_breaches

log = get_logger("scheduler")

LOCK_SLA_SWEEP = 726_101
LOCK_DISPATCH = 726_102
LOCK_WEEKLY_BRIEF = 726_103


async def run_locked(lock_key: int, name: str, work: Callable[[AsyncSession], Awaitable[object]]) -> bool:
    """Run `work` in a transaction if this process wins the advisory lock. Returns True if it ran."""
    try:
        async with get_sessionmaker()() as session, session.begin():
            got = (
                await session.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": lock_key})
            ).scalar()
            if not got:
                log.debug("job.skipped_locked", job=name)
                return False
            await work(session)
            return True
    except Exception:  # noqa: BLE001 - a failing tick must never kill the scheduler
        log.exception("job.failed", job=name)
        return False


async def sla_sweep_job() -> bool:
    return await run_locked(LOCK_SLA_SWEEP, "sla_sweep", lambda s: sweep_breaches(s))


async def dispatch_job() -> bool:
    dispatcher = NotificationDispatcher()
    return await run_locked(LOCK_DISPATCH, "dispatch", lambda s: dispatcher.dispatch_pending(s))


async def run_exclusive(lock_key: int, name: str, work: Callable[[], Awaitable[object]]) -> bool:
    """Session-level advisory lock held on a dedicated connection for long jobs (e.g. an LLM call)
    that must not keep a database transaction open. Returns True if this process ran the job."""
    try:
        async with get_engine().connect() as conn:
            got = (await conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": lock_key})).scalar()
            await conn.commit()
            if not got:
                log.info("job.skipped_locked", job=name)
                return False
            try:
                await work()
                return True
            finally:
                await conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": lock_key})
                await conn.commit()
    except Exception:  # noqa: BLE001
        log.exception("job.failed", job=name)
        return False


async def weekly_brief_job() -> bool:
    from app.services.brief_service import generate_scheduled_brief

    async def work() -> None:
        async with get_sessionmaker()() as session:
            outcome = await generate_scheduled_brief(get_llm_client(), session)
        log.info("job.weekly_brief", brief_id=str(outcome.record.id), source=outcome.record.source)
        await dispatch_job()  # deliver the brief_ready notification right away

    return await run_exclusive(LOCK_WEEKLY_BRIEF, "weekly_brief", work)


def build_scheduler() -> AsyncIOScheduler:
    s = get_settings()
    scheduler = AsyncIOScheduler(timezone=s.report_tz)
    common = {"max_instances": 1, "coalesce": True, "misfire_grace_time": 60}
    scheduler.add_job(sla_sweep_job, "interval", seconds=s.sla_sweep_interval_s, id="sla_sweep", **common)
    scheduler.add_job(dispatch_job, "interval", seconds=s.dispatch_interval_s, id="dispatch", **common)
    scheduler.add_job(
        weekly_brief_job,
        CronTrigger.from_crontab(s.brief_cron, timezone=s.report_tz),
        id="weekly_brief",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )
    return scheduler
