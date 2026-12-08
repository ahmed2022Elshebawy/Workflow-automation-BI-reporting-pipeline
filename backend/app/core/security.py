"""Optional API-key protection for write endpoints (enabled when API_KEY is set)."""

from __future__ import annotations

import hmac

from fastapi import Depends, Header

from app.config import Settings, get_settings
from app.core.errors import AppError


async def require_api_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    settings: Settings = Depends(get_settings),
) -> None:
    expected = settings.api_key.get_secret_value() if settings.api_key else ""
    if not expected:
        return  # auth disabled (development)
    if not x_api_key or not hmac.compare_digest(x_api_key.encode(), expected.encode()):
        raise AppError(401, "UNAUTHORIZED", "Missing or invalid X-API-Key header")
