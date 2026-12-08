"""Delivers queued notifications (outbox) to a webhook or the structured log, with retries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.logging_config import get_logger
from app.models import Notification
from app.schemas.enums import NotificationStatus, NotificationTarget

log = get_logger("dispatcher")
RETRY_BASE_S = 30


@dataclass
class DispatchStats:
    sent: int = 0
    retried: int = 0
    failed: int = 0

    @property
    def total(self) -> int:
        return self.sent + self.retried + self.failed


class NotificationDispatcher:
    def __init__(self, settings: Settings | None = None, http: httpx.AsyncClient | None = None) -> None:
        self.settings = settings or get_settings()
        self._http = http

    async def _post(self, url: str, body: dict) -> None:
        if self._http is not None:
            resp = await self._http.post(url, json=body)
        else:
            async with httpx.AsyncClient(timeout=self.settings.alert_webhook_timeout_s) as client:
                resp = await client.post(url, json=body)
        resp.raise_for_status()

    async def deliver(self, n: Notification) -> None:
        body = {"notification_id": n.id, "type": n.type, **n.payload}
        if n.target == NotificationTarget.WEBHOOK.value and n.destination:
            await self._post(n.destination, body)
        else:
            # Simulated channel: a structured log line any log shipper / SIEM can alert on.
            log.warning("ALERT", **{k: v for k, v in body.items() if k != "type"}, alert_type=n.type)

    def _due(self, n: Notification, now: datetime) -> bool:
        if n.attempts == 0:
            return True
        return now - n.created_at >= timedelta(seconds=RETRY_BASE_S * 2 ** (n.attempts - 1))

    async def dispatch_pending(self, session: AsyncSession, batch: int = 20) -> DispatchStats:
        """Caller owns the transaction. Rows are locked with SKIP LOCKED so workers never double-send."""
        now = datetime.now(UTC)
        rows = (
            (
                await session.execute(
                    select(Notification)
                    .where(Notification.status == NotificationStatus.PENDING.value)
                    .order_by(Notification.created_at)
                    .limit(batch)
                    .with_for_update(skip_locked=True)
                )
            )
            .scalars()
            .all()
        )

        stats = DispatchStats()
        for n in rows:
            if not self._due(n, now):
                continue
            n.attempts += 1
            try:
                await self.deliver(n)
            except Exception as exc:  # noqa: BLE001
                n.last_error = f"{type(exc).__name__}: {exc}"[:500]
                if n.attempts >= self.settings.notification_max_attempts:
                    n.status = NotificationStatus.FAILED.value
                    stats.failed += 1
                    log.error("alert.failed", notification_id=n.id, attempts=n.attempts, error=n.last_error)
                else:
                    stats.retried += 1
                    log.warning("alert.retry", notification_id=n.id, attempts=n.attempts, error=n.last_error)
            else:
                n.status = NotificationStatus.SENT.value
                n.sent_at = datetime.now(UTC)
                n.last_error = None
                stats.sent += 1
        if stats.total:
            log.info("dispatch.run", sent=stats.sent, retried=stats.retried, failed=stats.failed)
        return stats
