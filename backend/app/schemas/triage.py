"""LLM output contract for ticket triage (the `record_triage` tool)."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.enums import Category, Confidence, Department, Language, Priority, Sentiment

ARABIC_RE = re.compile(r"[؀-ۿ]")


class ExtractedEntities(BaseModel):
    """Verbatim extraction only: values are copied from the ticket text, never computed."""

    model_config = ConfigDict(extra="forbid")

    account_or_customer_id: str | None = Field(None, max_length=64)
    order_or_reference_id: str | None = Field(None, max_length=64)
    location_mentioned: str | None = Field(None, max_length=120)
    product_or_service: str | None = Field(None, max_length=120)
    monetary_amounts_mentioned: list[str] = Field(
        default_factory=list,
        max_length=5,
        description="Amounts exactly as written, with their currency, e.g. 'EGP 450' or '450 جنيه'. "
        "Never convert, round, sum or infer amounts.",
    )
    dates_mentioned: list[str] = Field(default_factory=list, max_length=5)


class TriageResult(BaseModel):
    """Structured triage. Enum values are always canonical English."""

    model_config = ConfigDict(extra="forbid")

    detected_language: Language
    category: Category
    priority: Priority
    priority_rationale: str = Field(
        ...,
        min_length=10,
        max_length=300,
        description="English. Why this priority (safety, outage scale, revenue impact, repeat contact).",
    )
    sentiment: Sentiment
    issue_tag: str = Field(
        ...,
        pattern=r"^[a-z][a-z0-9_]{2,39}$",
        description="Normalized snake_case theme used for grouping. Prefer a tag from the vocabulary.",
    )
    short_summary: str = Field(..., min_length=10, max_length=280, description="English summary.")
    short_summary_localized: str = Field(
        ..., min_length=5, max_length=400, description="The same summary written in detected_language."
    )
    recommended_department: Department
    suggested_action: str = Field(
        ..., min_length=5, max_length=500, description="Internal next step, English."
    )
    suggested_reply: str = Field(
        ...,
        min_length=10,
        max_length=1200,
        description="Customer-facing reply in detected_language. Empathetic; no promises of compensation "
        "or deadlines beyond the SLA.",
    )
    entities: ExtractedEntities
    confidence: Confidence
    requires_human_review: bool = Field(
        ..., description="True if ambiguous, abusive, a legal/safety threat, or confidence is low."
    )

    @model_validator(mode="after")
    def _language_consistency(self) -> TriageResult:
        if self.detected_language == Language.AR:
            if not ARABIC_RE.search(self.short_summary_localized):
                raise ValueError("short_summary_localized must be Arabic when detected_language='ar'")
            if not ARABIC_RE.search(self.suggested_reply):
                raise ValueError("suggested_reply must be Arabic when detected_language='ar'")
        elif ARABIC_RE.search(self.suggested_reply):
            raise ValueError("suggested_reply must be English when detected_language='en'")
        if ARABIC_RE.search(self.short_summary):
            raise ValueError("short_summary must be English")
        if ARABIC_RE.search(self.priority_rationale) or ARABIC_RE.search(self.suggested_action):
            raise ValueError("priority_rationale and suggested_action must be English")
        return self
