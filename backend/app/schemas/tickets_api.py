"""Request/response models for the ticket & notification APIs."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.enums import Channel, NotificationStatus, NotificationType, TicketStatus

EMAIL_PATTERN = r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$"


# ───────────────────────────── requests ─────────────────────────────
class CustomerIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(None, max_length=160)
    email: str | None = Field(None, max_length=254, pattern=EMAIL_PATTERN)
    phone: str | None = Field(None, max_length=32)
    external_ref: str | None = Field(None, max_length=64, description="Account / MSISDN / loyalty ID")


class IngestRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        json_schema_extra={
            "example": {
                "text": "طلبي رقم ORD-551203 متأخر 5 أيام والمندوب مش بيرد. دي تالت مرة أكلمكم!",
                "channel": "whatsapp",
                "customer": {"name": "أحمد سمير", "phone": "+201001234567", "external_ref": "CUST-55102"},
                "branch_code": "ALX-02",
            }
        },
    )

    text: str = Field(..., min_length=3, max_length=10_000)
    channel: Channel
    customer: CustomerIn | None = None
    branch_code: str | None = Field(None, max_length=16)
    received_at: datetime | None = Field(None, description="When the customer sent it; defaults to now (UTC)")

    @field_validator("branch_code")
    @classmethod
    def _upper(cls, v: str | None) -> str | None:
        return v.upper() if v else v


class StatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    status: TicketStatus
    note: str | None = Field(None, max_length=1000)
    actor: str = Field("agent", min_length=1, max_length=64, pattern=r"^[\w.@:-]+$")


# ───────────────────────────── responses ─────────────────────────────
class BranchOut(BaseModel):
    code: str
    name: str
    name_ar: str | None = None
    city: str


class CustomerOut(BaseModel):
    id: uuid.UUID
    name: str | None
    external_ref: str | None
    phone: str | None
    email: str | None
    preferred_language: str | None


class TriageOut(BaseModel):
    source: str
    detected_language: str
    category: str
    priority: str
    priority_rationale: str | None = None
    sentiment: str
    issue_tag: str
    short_summary: str
    short_summary_localized: str
    recommended_department: str
    suggested_action: str | None
    suggested_reply: str | None
    entities: dict[str, Any]
    confidence: str | None
    requires_human_review: bool


class SlaOut(BaseModel):
    policy_priority: str
    policy_resolution_hours: int | None
    sla_deadline: datetime
    first_response_at: datetime | None
    resolved_at: datetime | None
    sla_breached_at: datetime | None
    is_breached: bool
    sla_met: bool | None = Field(None, description="Computed by PostgreSQL; null while unresolved")
    resolution_hours: float | None = Field(None, description="Computed by PostgreSQL; null while unresolved")


class EscalationOut(BaseModel):
    triggered: bool
    notification_id: int | None = None
    target: str | None = None


class TicketOut(BaseModel):
    id: uuid.UUID
    ticket_number: str
    status: str
    channel: str
    language: str
    branch: BranchOut | None
    customer: CustomerOut | None
    raw_text: str
    created_at: datetime
    updated_at: datetime
    triage: TriageOut
    sla: SlaOut


class IngestResponse(TicketOut):
    escalation: EscalationOut


class TicketEventOut(BaseModel):
    id: int
    event_type: str
    from_status: str | None
    to_status: str | None
    actor: str
    note: str | None
    created_at: datetime


class LlmAttemptOut(BaseModel):
    purpose: str
    provider: str
    model: str
    prompt_version: str
    attempt: int
    status: str
    latency_ms: int | None
    input_tokens: int | None
    output_tokens: int | None
    error: str | None
    created_at: datetime


class TicketDetail(TicketOut):
    events: list[TicketEventOut]
    llm_calls: list[LlmAttemptOut]


class RetriageResponse(TicketOut):
    changes: dict[str, dict[str, Any]]
    escalation: EscalationOut


class TicketSummary(BaseModel):
    id: uuid.UUID
    ticket_number: str
    created_at: datetime
    status: str
    priority: str
    category: str
    issue_tag: str
    sentiment: str
    language: str
    channel: str
    branch_code: str | None
    short_summary: str
    short_summary_localized: str
    sla_deadline: datetime
    is_breached: bool
    requires_human_review: bool
    triage_source: str


class TicketListResponse(BaseModel):
    items: list[TicketSummary]
    count: int
    next_cursor: str | None


class NotificationOut(BaseModel):
    id: int
    type: NotificationType
    status: NotificationStatus
    target: str
    destination: str | None
    ticket_id: uuid.UUID | None
    ticket_number: str | None
    attempts: int
    last_error: str | None
    payload: dict[str, Any]
    created_at: datetime
    sent_at: datetime | None


class NotificationListResponse(BaseModel):
    items: list[NotificationOut]
    count: int
