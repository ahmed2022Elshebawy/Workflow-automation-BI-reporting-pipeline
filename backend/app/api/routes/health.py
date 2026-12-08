"""Liveness and readiness probes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.session import get_session

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict[str, str]:
    """Process is up (no dependencies checked)."""
    return {"status": "ok"}


@router.get("/ready")
async def ready(response: Response, session: AsyncSession = Depends(get_session)) -> dict:
    """Dependencies are reachable and the schema is migrated."""
    s = get_settings()
    checks: dict[str, object] = {"llm_provider": s.effective_llm_provider}
    try:
        checks["db"] = "ok"
        checks["schema_revision"] = (
            await session.execute(text("SELECT version_num FROM alembic_version"))
        ).scalar_one_or_none()
        checks["tickets"] = (await session.execute(text("SELECT count(*) FROM tickets"))).scalar_one()
    except Exception as exc:  # noqa: BLE001
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable", "db": "error", "error": exc.__class__.__name__}
    return {"status": "ready", **checks}
