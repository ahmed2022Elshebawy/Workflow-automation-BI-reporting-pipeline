"""Widen llm_calls.prompt_version to 32 chars ('executive_brief_v1' did not fit in 16).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "llm_calls",
        "prompt_version",
        type_=sa.String(32),
        existing_type=sa.String(16),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.execute("UPDATE llm_calls SET prompt_version = left(prompt_version, 16)")
    op.alter_column(
        "llm_calls",
        "prompt_version",
        type_=sa.String(16),
        existing_type=sa.String(32),
        existing_nullable=False,
    )
