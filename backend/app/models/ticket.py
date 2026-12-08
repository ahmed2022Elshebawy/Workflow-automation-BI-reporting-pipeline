"""Tickets and their event history."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Sequence,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.customer import Customer
from app.models.reference import Branch
from app.schemas.enums import (
    Category,
    Channel,
    Confidence,
    Sentiment,
    TicketEventType,
    TicketStatus,
    TriageSource,
    sql_in,
)

ticket_number_seq = Sequence("ticket_number_seq", start=1001, metadata=Base.metadata)

TICKET_NUMBER_DEFAULT = text("('TKT-' || lpad(nextval('ticket_number_seq')::text, 6, '0'))")
RESOLUTION_HOURS_EXPR = "(EXTRACT(EPOCH FROM (resolved_at - created_at)) / 3600.0)"
SLA_MET_EXPR = "CASE WHEN resolved_at IS NULL THEN NULL ELSE resolved_at <= sla_deadline END"


class Ticket(Base):
    __tablename__ = "tickets"
    __mapper_args__ = {"eager_defaults": True}
    __table_args__ = (
        CheckConstraint(f"channel IN {sql_in(Channel)}", name="channel"),
        CheckConstraint("language IN ('en','ar')", name="language"),
        CheckConstraint("char_length(raw_text) BETWEEN 3 AND 10000", name="raw_text_length"),
        CheckConstraint(f"category IN {sql_in(Category)}", name="category"),
        CheckConstraint(f"sentiment IN {sql_in(Sentiment)}", name="sentiment"),
        CheckConstraint("issue_tag ~ '^[a-z][a-z0-9_]{2,39}$'", name="issue_tag_format"),
        CheckConstraint(f"triage_source IN {sql_in(TriageSource)}", name="triage_source"),
        CheckConstraint(
            f"triage_confidence IS NULL OR triage_confidence IN {sql_in(Confidence)}",
            name="triage_confidence",
        ),
        CheckConstraint(f"status IN {sql_in(TicketStatus)}", name="status"),
        CheckConstraint(
            "(status IN ('resolved','closed')) = (resolved_at IS NOT NULL)", name="resolved_consistency"
        ),
        CheckConstraint("resolved_at IS NULL OR resolved_at >= created_at", name="resolved_after_created"),
        CheckConstraint("sla_deadline > created_at", name="deadline_after_created"),
        Index("ix_tickets_created_at", text("created_at DESC")),
        Index("ix_tickets_resolved_at", "resolved_at", postgresql_where=text("resolved_at IS NOT NULL")),
        Index("ix_tickets_status_priority", "status", "priority"),
        Index("ix_tickets_category_created", "category", "created_at"),
        Index("ix_tickets_issue_tag_created", "issue_tag", "created_at"),
        Index("ix_tickets_branch_created", "branch_id", "created_at"),
        Index("ix_tickets_customer", "customer_id"),
        Index(
            "ix_tickets_open_deadline",
            "sla_deadline",
            postgresql_where=text("status IN ('open','in_progress')"),
        ),
        Index(
            "ix_tickets_critical_feed",
            text("created_at DESC"),
            postgresql_where=text("priority = 'Critical'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    ticket_number: Mapped[str] = mapped_column(
        String(20), unique=True, nullable=False, server_default=TICKET_NUMBER_DEFAULT
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL")
    )
    branch_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("branches.id"))
    raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(String(2), nullable=False)

    # AI triage output (standardized English enums)
    category: Mapped[str] = mapped_column(String(24), nullable=False)
    priority: Mapped[str] = mapped_column(String(10), ForeignKey("sla_policies.priority"), nullable=False)
    sentiment: Mapped[str] = mapped_column(String(16), nullable=False)
    issue_tag: Mapped[str] = mapped_column(String(40), nullable=False)
    department_code: Mapped[str] = mapped_column(String(32), ForeignKey("departments.code"), nullable=False)
    short_summary_en: Mapped[str] = mapped_column(Text, nullable=False)
    short_summary_localized: Mapped[str] = mapped_column(Text, nullable=False)
    suggested_action: Mapped[str | None] = mapped_column(Text)
    suggested_reply: Mapped[str | None] = mapped_column(Text)
    entities: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    triage_source: Mapped[str] = mapped_column(String(16), nullable=False)
    triage_confidence: Mapped[str | None] = mapped_column(String(8))
    requires_human_review: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")

    # Lifecycle & SLA
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=TicketStatus.OPEN.value)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    first_response_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sla_deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sla_breached_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    # Deterministic derived columns — computed by PostgreSQL, never by the LLM.
    resolution_hours: Mapped[Decimal | None] = mapped_column(
        Numeric(10, 2), Computed(RESOLUTION_HOURS_EXPR, persisted=True)
    )
    sla_met: Mapped[bool | None] = mapped_column(Boolean, Computed(SLA_MET_EXPR, persisted=True))

    events: Mapped[list[TicketEvent]] = relationship(
        back_populates="ticket", cascade="all, delete-orphan", order_by="TicketEvent.created_at", lazy="raise"
    )
    # Many-to-one lookups used by every read path; joined eagerly (async sessions can't lazy-load).
    branch: Mapped[Branch | None] = relationship(lazy="joined", viewonly=True)
    customer: Mapped[Customer | None] = relationship(lazy="joined", viewonly=True)


class TicketEvent(Base):
    __tablename__ = "ticket_events"
    __table_args__ = (
        CheckConstraint(f"event_type IN {sql_in(TicketEventType)}", name="event_type"),
        Index("ix_ticket_events_ticket", "ticket_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticket_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(16))
    to_status: Mapped[str | None] = mapped_column(String(16))
    actor: Mapped[str] = mapped_column(String(64), nullable=False, server_default="system")
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    ticket: Mapped[Ticket] = relationship(back_populates="events")
