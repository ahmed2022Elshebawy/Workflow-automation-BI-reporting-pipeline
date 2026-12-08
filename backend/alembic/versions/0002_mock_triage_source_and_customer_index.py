"""Allow triage_source='mock' and index tickets.customer_id.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-30

* 'mock' labels tickets classified by the offline deterministic classifier (no API key),
  so they are never confused with real LLM output in analytics or audits.
* ix_tickets_customer supports customer history lookups during ingestion.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CK = "ck_tickets_triage_source"


def upgrade() -> None:
    op.drop_constraint(op.f(CK), "tickets", type_="check")
    op.create_check_constraint(
        op.f(CK), "tickets", "triage_source IN ('llm','mock','rules_fallback','seed','manual')"
    )
    op.create_index("ix_tickets_customer", "tickets", ["customer_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_tickets_customer", table_name="tickets")
    op.execute("UPDATE tickets SET triage_source = 'rules_fallback' WHERE triage_source = 'mock'")
    op.drop_constraint(op.f(CK), "tickets", type_="check")
    op.create_check_constraint(
        op.f(CK), "tickets", "triage_source IN ('llm','rules_fallback','seed','manual')"
    )
