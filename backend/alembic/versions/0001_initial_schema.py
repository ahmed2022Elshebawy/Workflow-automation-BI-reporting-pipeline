"""Initial schema: reference data, tickets, events, notifications outbox, briefs, LLM audit log.

Revision ID: 0001
Revises:
Create Date: 2026-11-29

Besides the tables this migration also creates:
  * the pgcrypto extension (gen_random_uuid on older PG; harmless on 13+)
  * ticket_number_seq (feeds the TKT-000123 default)
  * a set_updated_at() trigger for tickets and sla_policies
  * required reference rows: SLA policies and departments (configuration, not demo data)
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


SLA_POLICIES = [
    # priority, first_response_minutes, resolution_hours (calendar hours)
    ("Critical", 15, 4),
    ("High", 60, 8),
    ("Medium", 240, 24),
    ("Low", 480, 72),
]

DEPARTMENTS = [
    ("TECHNICAL_SUPPORT", "Technical Support & Network Operations"),
    ("BILLING_FINANCE", "Billing & Finance"),
    ("LOGISTICS", "Logistics & Fulfillment"),
    ("BRANCH_OPERATIONS", "Branch & Field Operations"),
    ("CUSTOMER_CARE", "Customer Care"),
]

UPDATED_AT_TABLES = ("tickets", "sla_policies")


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")
    op.execute("CREATE SEQUENCE IF NOT EXISTS ticket_number_seq START WITH 1001")

    op.create_table(
        "branches",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("code", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("name_ar", sa.String(length=120), nullable=True),
        sa.Column("city", sa.String(length=80), nullable=False),
        sa.Column("region", sa.String(length=80), nullable=False),
        sa.Column("country_code", sa.String(length=2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_branches")),
        sa.UniqueConstraint("code", name=op.f("uq_branches_code")),
    )
    op.create_table(
        "customers",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("external_ref", sa.String(length=64), nullable=True),
        sa.Column("name", sa.String(length=160), nullable=True),
        sa.Column("email", sa.String(length=254), nullable=True),
        sa.Column("phone", sa.String(length=32), nullable=True),
        sa.Column("preferred_language", sa.String(length=2), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("preferred_language IN ('en','ar')", name=op.f("ck_customers_preferred_language")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customers")),
        sa.UniqueConstraint("external_ref", name=op.f("uq_customers_external_ref")),
    )
    op.create_index("ix_customers_email_lower", "customers", [sa.text("lower(email)")], unique=False)
    op.create_index("ix_customers_phone", "customers", ["phone"], unique=False)
    op.create_table(
        "departments",
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("escalation_webhook_url", sa.Text(), nullable=True),
        sa.Column("escalation_email", sa.String(length=254), nullable=True),
        sa.PrimaryKeyConstraint("code", name=op.f("pk_departments")),
    )
    op.create_table(
        "executive_briefs",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_days", sa.SmallInteger(), server_default="7", nullable=False),
        sa.Column("current_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("current_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("prior_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("prior_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("metrics_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("brief", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("grounding_passed", sa.Boolean(), nullable=False),
        sa.Column(
            "grounding_issues",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("trigger", sa.String(length=12), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("source IN ('llm','template_fallback')", name=op.f("ck_executive_briefs_source")),
        sa.CheckConstraint("trigger IN ('manual','scheduled')", name=op.f("ck_executive_briefs_trigger")),
        sa.CheckConstraint("window_days BETWEEN 1 AND 90", name=op.f("ck_executive_briefs_window_days")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_executive_briefs")),
    )
    op.create_index("ix_briefs_created", "executive_briefs", [sa.text("created_at DESC")], unique=False)
    op.create_table(
        "sla_policies",
        sa.Column("priority", sa.String(length=10), nullable=False),
        sa.Column("first_response_minutes", sa.Integer(), nullable=False),
        sa.Column("resolution_hours", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "priority IN ('Critical','High','Medium','Low')", name=op.f("ck_sla_policies_priority")
        ),
        sa.CheckConstraint(
            "first_response_minutes > 0", name=op.f("ck_sla_policies_first_response_positive")
        ),
        sa.CheckConstraint("resolution_hours > 0", name=op.f("ck_sla_policies_resolution_positive")),
        sa.PrimaryKeyConstraint("priority", name=op.f("pk_sla_policies")),
    )
    op.create_table(
        "tickets",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "ticket_number",
            sa.String(length=20),
            server_default=sa.text("('TKT-' || lpad(nextval('ticket_number_seq')::text, 6, '0'))"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("customer_id", sa.UUID(), nullable=True),
        sa.Column("branch_id", sa.Integer(), nullable=True),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("language", sa.String(length=2), nullable=False),
        sa.Column("category", sa.String(length=24), nullable=False),
        sa.Column("priority", sa.String(length=10), nullable=False),
        sa.Column("sentiment", sa.String(length=16), nullable=False),
        sa.Column("issue_tag", sa.String(length=40), nullable=False),
        sa.Column("department_code", sa.String(length=32), nullable=False),
        sa.Column("short_summary_en", sa.Text(), nullable=False),
        sa.Column("short_summary_localized", sa.Text(), nullable=False),
        sa.Column("suggested_action", sa.Text(), nullable=True),
        sa.Column("suggested_reply", sa.Text(), nullable=True),
        sa.Column(
            "entities",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("triage_source", sa.String(length=16), nullable=False),
        sa.Column("triage_confidence", sa.String(length=8), nullable=True),
        sa.Column("requires_human_review", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("status", sa.String(length=16), server_default="open", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("first_response_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sla_deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sla_breached_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column(
            "resolution_hours",
            sa.Numeric(precision=10, scale=2),
            sa.Computed("(EXTRACT(EPOCH FROM (resolved_at - created_at)) / 3600.0)", persisted=True),
            nullable=True,
        ),
        sa.Column(
            "sla_met",
            sa.Boolean(),
            sa.Computed(
                "CASE WHEN resolved_at IS NULL THEN NULL ELSE resolved_at <= sla_deadline END", persisted=True
            ),
            nullable=True,
        ),
        sa.CheckConstraint(
            "(status IN ('resolved','closed')) = (resolved_at IS NOT NULL)",
            name=op.f("ck_tickets_resolved_consistency"),
        ),
        sa.CheckConstraint(
            "category IN ('Technical','Billing','Delivery/Logistics','Operations','General')",
            name=op.f("ck_tickets_category"),
        ),
        sa.CheckConstraint("channel IN ('web','email','whatsapp')", name=op.f("ck_tickets_channel")),
        sa.CheckConstraint("issue_tag ~ '^[a-z][a-z0-9_]{2,39}$'", name=op.f("ck_tickets_issue_tag_format")),
        sa.CheckConstraint("language IN ('en','ar')", name=op.f("ck_tickets_language")),
        sa.CheckConstraint(
            "sentiment IN ('Positive','Neutral','Negative','Very Negative')",
            name=op.f("ck_tickets_sentiment"),
        ),
        sa.CheckConstraint(
            "status IN ('open','in_progress','resolved','closed')", name=op.f("ck_tickets_status")
        ),
        sa.CheckConstraint(
            "triage_confidence IS NULL OR triage_confidence IN ('high','medium','low')",
            name=op.f("ck_tickets_triage_confidence"),
        ),
        sa.CheckConstraint(
            "triage_source IN ('llm','rules_fallback','seed','manual')", name=op.f("ck_tickets_triage_source")
        ),
        sa.CheckConstraint(
            "char_length(raw_text) BETWEEN 3 AND 10000", name=op.f("ck_tickets_raw_text_length")
        ),
        sa.CheckConstraint(
            "resolved_at IS NULL OR resolved_at >= created_at", name=op.f("ck_tickets_resolved_after_created")
        ),
        sa.CheckConstraint("sla_deadline > created_at", name=op.f("ck_tickets_deadline_after_created")),
        sa.ForeignKeyConstraint(["branch_id"], ["branches.id"], name=op.f("fk_tickets_branch_id_branches")),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customers.id"],
            name=op.f("fk_tickets_customer_id_customers"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["department_code"], ["departments.code"], name=op.f("fk_tickets_department_code_departments")
        ),
        sa.ForeignKeyConstraint(
            ["priority"], ["sla_policies.priority"], name=op.f("fk_tickets_priority_sla_policies")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tickets")),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_tickets_idempotency_key")),
        sa.UniqueConstraint("ticket_number", name=op.f("uq_tickets_ticket_number")),
    )
    op.create_index("ix_tickets_branch_created", "tickets", ["branch_id", "created_at"], unique=False)
    op.create_index("ix_tickets_category_created", "tickets", ["category", "created_at"], unique=False)
    op.create_index("ix_tickets_created_at", "tickets", [sa.text("created_at DESC")], unique=False)
    op.create_index(
        "ix_tickets_critical_feed",
        "tickets",
        [sa.text("created_at DESC")],
        unique=False,
        postgresql_where=sa.text("priority = 'Critical'"),
    )
    op.create_index("ix_tickets_issue_tag_created", "tickets", ["issue_tag", "created_at"], unique=False)
    op.create_index(
        "ix_tickets_open_deadline",
        "tickets",
        ["sla_deadline"],
        unique=False,
        postgresql_where=sa.text("status IN ('open','in_progress')"),
    )
    op.create_index(
        "ix_tickets_resolved_at",
        "tickets",
        ["resolved_at"],
        unique=False,
        postgresql_where=sa.text("resolved_at IS NOT NULL"),
    )
    op.create_index("ix_tickets_status_priority", "tickets", ["status", "priority"], unique=False)
    op.create_table(
        "llm_calls",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("purpose", sa.String(length=16), nullable=False),
        sa.Column("ticket_id", sa.UUID(), nullable=True),
        sa.Column("brief_id", sa.UUID(), nullable=True),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("prompt_version", sa.String(length=16), nullable=False),
        sa.Column("attempt", sa.SmallInteger(), server_default="1", nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("response", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("purpose IN ('triage','brief')", name=op.f("ck_llm_calls_purpose")),
        sa.CheckConstraint(
            "status IN ('success','validation_error','api_error','timeout')", name=op.f("ck_llm_calls_status")
        ),
        sa.ForeignKeyConstraint(
            ["brief_id"],
            ["executive_briefs.id"],
            name=op.f("fk_llm_calls_brief_id_executive_briefs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id"], ["tickets.id"], name=op.f("fk_llm_calls_ticket_id_tickets"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_calls")),
    )
    op.create_index("ix_llm_calls_created", "llm_calls", [sa.text("created_at DESC")], unique=False)
    op.create_index("ix_llm_calls_ticket", "llm_calls", ["ticket_id"], unique=False)
    op.create_table(
        "notifications",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("type", sa.String(length=24), nullable=False),
        sa.Column("ticket_id", sa.UUID(), nullable=True),
        sa.Column("brief_id", sa.UUID(), nullable=True),
        sa.Column("target", sa.String(length=16), nullable=False),
        sa.Column("destination", sa.Text(), nullable=True),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=12), server_default="pending", nullable=False),
        sa.Column("attempts", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('pending','sent','failed')", name=op.f("ck_notifications_status")),
        sa.CheckConstraint("target IN ('log','webhook','email')", name=op.f("ck_notifications_target")),
        sa.CheckConstraint(
            "type IN ('critical_escalation','sla_breach','brief_ready')", name=op.f("ck_notifications_type")
        ),
        sa.ForeignKeyConstraint(
            ["brief_id"],
            ["executive_briefs.id"],
            name=op.f("fk_notifications_brief_id_executive_briefs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id"], ["tickets.id"], name=op.f("fk_notifications_ticket_id_tickets"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notifications")),
        sa.UniqueConstraint("ticket_id", "type", name="uq_notification_per_ticket"),
    )
    op.create_index(
        "ix_notifications_pending",
        "notifications",
        ["created_at"],
        unique=False,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_table(
        "ticket_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("ticket_id", sa.UUID(), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("from_status", sa.String(length=16), nullable=True),
        sa.Column("to_status", sa.String(length=16), nullable=True),
        sa.Column("actor", sa.String(length=64), server_default="system", nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "event_type IN ('created','triaged','status_changed','escalated','sla_breached','retriaged','note')",
            name=op.f("ck_ticket_events_event_type"),
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id"], ["tickets.id"], name=op.f("fk_ticket_events_ticket_id_tickets"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ticket_events")),
    )
    op.create_index("ix_ticket_events_ticket", "ticket_events", ["ticket_id", "created_at"], unique=False)

    # Keep updated_at correct even for raw-SQL updates (not just ORM writes).
    op.execute(
        """
        CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger AS $$
        BEGIN
            NEW.updated_at := now();
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    for table in UPDATED_AT_TABLES:
        op.execute(
            f"CREATE TRIGGER trg_{table}_updated_at BEFORE UPDATE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
        )

    sla_table = sa.table(
        "sla_policies",
        sa.column("priority", sa.String),
        sa.column("first_response_minutes", sa.Integer),
        sa.column("resolution_hours", sa.Integer),
    )
    op.bulk_insert(
        sla_table,
        [{"priority": p, "first_response_minutes": fr, "resolution_hours": rh} for p, fr, rh in SLA_POLICIES],
    )
    dept_table = sa.table("departments", sa.column("code", sa.String), sa.column("name", sa.String))
    op.bulk_insert(dept_table, [{"code": c, "name": n} for c, n in DEPARTMENTS])


def downgrade() -> None:
    for table in UPDATED_AT_TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_updated_at ON {table}")
    op.execute("DROP FUNCTION IF EXISTS set_updated_at()")
    op.drop_index("ix_ticket_events_ticket", table_name="ticket_events")
    op.drop_table("ticket_events")
    op.drop_index(
        "ix_notifications_pending", table_name="notifications", postgresql_where=sa.text("status = 'pending'")
    )
    op.drop_table("notifications")
    op.drop_index("ix_llm_calls_ticket", table_name="llm_calls")
    op.drop_index("ix_llm_calls_created", table_name="llm_calls")
    op.drop_table("llm_calls")
    op.drop_index("ix_tickets_status_priority", table_name="tickets")
    op.drop_index(
        "ix_tickets_resolved_at", table_name="tickets", postgresql_where=sa.text("resolved_at IS NOT NULL")
    )
    op.drop_index(
        "ix_tickets_open_deadline",
        table_name="tickets",
        postgresql_where=sa.text("status IN ('open','in_progress')"),
    )
    op.drop_index("ix_tickets_issue_tag_created", table_name="tickets")
    op.drop_index(
        "ix_tickets_critical_feed", table_name="tickets", postgresql_where=sa.text("priority = 'Critical'")
    )
    op.drop_index("ix_tickets_created_at", table_name="tickets")
    op.drop_index("ix_tickets_category_created", table_name="tickets")
    op.drop_index("ix_tickets_branch_created", table_name="tickets")
    op.drop_table("tickets")
    op.drop_table("sla_policies")
    op.drop_index("ix_briefs_created", table_name="executive_briefs")
    op.drop_table("executive_briefs")
    op.drop_table("departments")
    op.drop_index("ix_customers_phone", table_name="customers")
    op.drop_index("ix_customers_email_lower", table_name="customers")
    op.drop_table("customers")
    op.drop_table("branches")
    op.execute("DROP SEQUENCE IF EXISTS ticket_number_seq")
