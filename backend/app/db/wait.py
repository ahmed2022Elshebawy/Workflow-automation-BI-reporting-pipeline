"""Block until PostgreSQL accepts connections (used by entrypoint.sh)."""

from __future__ import annotations

import asyncio
import sys
import time

import asyncpg

from app.config import get_settings


async def wait_for_db(timeout_s: float = 60.0, interval_s: float = 1.5) -> None:
    s = get_settings()
    dsn = s.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    deadline = time.monotonic() + timeout_s
    attempt = 0
    while True:
        attempt += 1
        try:
            conn = await asyncpg.connect(dsn, timeout=5)
            await conn.execute("SELECT 1")
            await conn.close()
            print(f"[wait] database ready after {attempt} attempt(s)")
            return
        except Exception as exc:  # noqa: BLE001 - any failure means "not ready yet"
            if time.monotonic() > deadline:
                print(f"[wait] database not reachable after {timeout_s}s: {exc!r}", file=sys.stderr)
                raise SystemExit(1) from exc
            await asyncio.sleep(interval_s)


if __name__ == "__main__":
    asyncio.run(wait_for_db())
