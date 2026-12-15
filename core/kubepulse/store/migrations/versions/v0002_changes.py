"""Change journal: the `changes` table (data-formats §8, ADR-0009; Phase 2 slice 1, track B2).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-15

One row per change record. `seq` is an integer key in insert order (cursor tie-break); `id` is the
deterministic §8 id, unique, so a record written twice (two replicas, a leader change) is stored
once. Indexed by time, by object key and time, and by (namespace, kind, name) for the API filters.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision: str | None = "0001"
branch_labels: str | None = None
depends_on: str | None = None

TS = sa.String(32)


def upgrade() -> None:
    op.create_table(
        "changes",
        sa.Column("seq", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("id", sa.String(32), nullable=False),
        sa.Column("ts", TS, nullable=False),
        sa.Column("object_key", sa.String(1024), nullable=False),
        sa.Column("api_group", sa.String(253), nullable=False),
        sa.Column("kind", sa.String(253), nullable=False),
        sa.Column("namespace", sa.String(253), nullable=False),
        sa.Column("name", sa.String(253), nullable=False),
        sa.Column("uid", sa.String(64), nullable=True),
        sa.Column("op", sa.String(8), nullable=False),
        sa.Column("actor", sa.String(16), nullable=False),
        sa.Column("manager", sa.String(256), nullable=True),
        sa.Column("manager_operation", sa.String(16), nullable=True),
        sa.Column("category", sa.String(16), nullable=False),
        sa.Column("generation_before", sa.Integer(), nullable=True),
        sa.Column("generation_after", sa.Integer(), nullable=True),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("fields", sa.JSON(), nullable=False),
        sa.Column("diff", sa.JSON(), nullable=False),
        sa.Column("redacted", sa.Boolean(), nullable=False),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_index("ux_changes_id", "changes", ["id"], unique=True)
    op.create_index("ix_changes_ts", "changes", ["ts", "seq"])
    op.create_index("ix_changes_object", "changes", ["object_key", "ts"])
    op.create_index("ix_changes_target", "changes", ["namespace", "kind", "name"])


def downgrade() -> None:
    op.drop_index("ix_changes_target", table_name="changes")
    op.drop_index("ix_changes_object", table_name="changes")
    op.drop_index("ix_changes_ts", table_name="changes")
    op.drop_index("ux_changes_id", table_name="changes")
    op.drop_table("changes")
