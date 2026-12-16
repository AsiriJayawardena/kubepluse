"""Runtime detections: the `detections` table (data-formats §5; Phase 2 slice 3a, track D2).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-16

One row per detection. `id` is the deterministic §5 id (detector, mode, entity kind, entity and
window), so a window scored twice, or by a new leader, is stored once. `features` holds the
contributing signals' feature names between pipes, for the API's `feature` filter. Indexed by time,
by entity and time, and by detector and time. Pruned by `intelligence.runtime.detectionRetentionDays`.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision: str | None = "0003"
branch_labels: str | None = None
depends_on: str | None = None

TS = sa.String(32)


def upgrade() -> None:
    op.create_table(
        "detections",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("ts", TS, nullable=False),
        sa.Column("detector", sa.String(64), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("entity_kind", sa.String(16), nullable=False),
        sa.Column("entity", sa.String(512), nullable=False),
        sa.Column("risk", sa.Float(), nullable=False),
        sa.Column("contributing_signals", sa.JSON(), nullable=False),
        sa.Column("features", sa.Text(), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("rollout_id", sa.String(64), nullable=True),
        sa.Column("step_id", sa.String(64), nullable=True),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_index("ix_detections_ts", "detections", ["ts"])
    op.create_index("ix_detections_entity", "detections", ["entity_kind", "entity", "ts"])
    op.create_index("ix_detections_detector", "detections", ["detector", "ts"])


def downgrade() -> None:
    op.drop_index("ix_detections_detector", table_name="detections")
    op.drop_index("ix_detections_entity", table_name="detections")
    op.drop_index("ix_detections_ts", table_name="detections")
    op.drop_table("detections")
