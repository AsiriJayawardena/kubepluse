"""Approved fixes: `fixes` and `provider_calls.fix_id` (ADR-0011; Phase 3).

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-28

- `fixes`: one row per fix (data-formats §11), from the request to its end. It outlives the
  RemediationFix in the cluster and is kept for `audit.retentionDays`.
- `provider_calls.fix_id` (nullable): the fix whose pick a call belongs to (`kind` fix_choice). Earlier
  calls belong to none.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision: str | None = "0013"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "fixes",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("trigger_type", sa.String(16), nullable=False),
        sa.Column("trigger_id", sa.String(64), nullable=False),
        sa.Column("ask_model", sa.Boolean(), nullable=False),
        sa.Column("requested_by", sa.String(256), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column("owner", sa.String(128), nullable=True),
        sa.Column("plan_hash", sa.String(64), nullable=True),
        sa.Column("candidates", sa.JSON(), nullable=False),
        sa.Column("dropped", sa.JSON(), nullable=False),
        sa.Column("choice", sa.JSON(), nullable=True),
        sa.Column("choice_ms", sa.Integer(), nullable=True),
        sa.Column("approval", sa.JSON(), nullable=True),
        sa.Column("verification", sa.JSON(), nullable=True),
        sa.Column("undo", sa.JSON(), nullable=True),
        sa.Column("baseline", sa.JSON(), nullable=True),
        sa.Column("undo_requests", sa.Integer(), nullable=False),
        sa.Column("pack", sa.JSON(), nullable=True),
        sa.Column("timeline", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.String(32), nullable=False),
        sa.Column("updated_at", sa.String(32), nullable=False),
        sa.Column("expires_at", sa.String(32), nullable=True),
        sa.Column("applied_at", sa.String(32), nullable=True),
        sa.Column("undo_command", sa.Text(), nullable=True),
        sa.Column("completed_at", sa.String(32), nullable=True),
        sa.Column("acknowledged_at", sa.String(32), nullable=True),
    )
    op.create_index("ix_fixes_created", "fixes", ["created_at", "id"])
    op.create_index("ix_fixes_state", "fixes", ["state", "created_at"])
    op.create_index("ix_fixes_trigger", "fixes", ["trigger_type", "trigger_id", "created_at"])
    op.create_index("ix_fixes_applied", "fixes", ["applied_at", "id"])
    op.create_index("ix_fixes_completed", "fixes", ["completed_at"])
    with op.batch_alter_table("provider_calls") as batch:
        batch.add_column(sa.Column("fix_id", sa.String(32), nullable=True))
    op.create_index("ix_provider_calls_fix", "provider_calls", ["fix_id"])


def downgrade() -> None:
    op.drop_index("ix_provider_calls_fix", table_name="provider_calls")
    with op.batch_alter_table("provider_calls") as batch:
        batch.drop_column("fix_id")
    op.drop_table("fixes")
