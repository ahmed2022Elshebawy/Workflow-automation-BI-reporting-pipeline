"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api.routes import analytics, health, meta, notifications, reports, tickets
from app.config import get_settings
from app.core.errors import install_error_handlers
from app.core.middleware import install_middleware
from app.db.session import dispose_engine
from app.llm.factory import get_llm_client
from app.logging_config import configure_logging, get_logger

log = get_logger("app")

APP_VERSION = __version__
DASHBOARD_DIR = Path(__file__).resolve().parents[1] / "dashboard"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    s = get_settings()
    client = get_llm_client()
    log.info(
        "app.startup",
        env=s.app_env,
        llm_provider=client.provider,
        llm_model=client.model,
        auth_enabled=bool(s.api_key and s.api_key.get_secret_value()),
    )
    scheduler = None
    if s.scheduler_enabled:
        from app.scheduler.jobs import build_scheduler

        scheduler = build_scheduler()
        scheduler.start()
        log.info("scheduler.started", jobs=[j.id for j in scheduler.get_jobs()])
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.shutdown(wait=False)
        await dispose_engine()
        log.info("app.shutdown")


def create_app() -> FastAPI:
    s = get_settings()
    configure_logging(s.log_level, s.log_format)
    app = FastAPI(
        title="Ops Intel — Workflow Automation & AI BI",
        version=APP_VERSION,
        description="Bilingual (EN/AR) ticket triage, SLA tracking, escalation and BI reporting.",
        lifespan=lifespan,
    )
    install_middleware(app)
    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(tickets.router)
    app.include_router(notifications.router)
    app.include_router(analytics.router)
    app.include_router(reports.router)
    app.include_router(meta.router)

    # Executive dashboard (static, fully offline: vendored Chart.js + prebuilt Tailwind CSS)
    if DASHBOARD_DIR.is_dir():
        app.mount("/dashboard", StaticFiles(directory=DASHBOARD_DIR), name="dashboard")

        @app.get("/", include_in_schema=False)
        async def dashboard_index() -> FileResponse:
            return FileResponse(DASHBOARD_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
