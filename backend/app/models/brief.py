from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, DateTime, Index, SmallInteger, String, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ExecutiveBriefRecord(Base):
    __tablename__ = "executive_briefs"
    __table_args__ = (
        CheckConstraint("source IN ('llm','template_fallback')", name="source"),
        CheckConstraint("trigger IN ('manual','scheduled')", name="trigger"),
        CheckConstraint("window_days BETWEEN 1 AND 90", name="window_days"),
        Index("ix_briefs_created", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    window_days: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="7")
    current_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    current_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    prior_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    prior_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    metrics_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    brief: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    grounding_passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    grounding_issues: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    trigger: Mapped[str] = mapped_column(String(12), nullable=False)
    model: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
