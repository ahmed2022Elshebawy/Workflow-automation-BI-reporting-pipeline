"""Request-ID propagation + structured access log."""

from __future__ import annotations

import re
import time
import uuid

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

from app.core.context import reset_request_id, set_request_id
from app.logging_config import get_logger

log = get_logger("http")
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def install_middleware(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_context(request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if _SAFE_ID.match(incoming) else uuid.uuid4().hex[:16]
        token = set_request_id(request_id)
        structlog.contextvars.bind_contextvars(request_id=request_id)
        started = time.perf_counter()
        status = 500
        try:
            try:
                response = await call_next(request)
            except Exception as exc:  # noqa: BLE001 - last-resort envelope that still carries the request id
                from app.core.errors import error_body

                log.exception("unhandled_error", error_type=type(exc).__name__)
                response = JSONResponse(
                    error_body("INTERNAL_ERROR", "An unexpected error occurred"), status_code=500
                )
            status = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            if request.url.path not in ("/health", "/ready"):
                log.info(
                    "http.request",
                    method=request.method,
                    path=request.url.path,
                    status=status,
                    duration_ms=round((time.perf_counter() - started) * 1000, 1),
                )
            structlog.contextvars.unbind_contextvars("request_id")
            reset_request_id(token)
