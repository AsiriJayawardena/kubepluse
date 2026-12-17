"""Rollout tracking: `rollouts`, `rollout_steps` and `recommendations` (Phase 2 slice 3b, track R2).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-17

- `rollouts`: one row per watched rollout (data-formats §5 RolloutContext; crds.md RolloutMonitor),
  with its latest recommendation, the recommender's hysteresis state (restored by a new leader) and
  the CR status core last computed (re-patched when a status write failed).
- `rollout_steps`: the rollout's steps, keyed by (rollout id, step id); step ids are stable as the
  node history grows.
- `recommendations`: one §5 Recommendation per (rollout, evaluated window), unique on the pair.
- `detections` gains an index on (rollout_id, ts) for `GET /rollouts/{id}/detections`.

Finished rollouts and recommendation rows are pruned by `intelligence.runtime.detectionRetentionDays`.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision: str | None = "0004"
branch_labels: str | None = None
depends_on: str | None = None

TS = sa.String(32)


def upgrade() -> None:
    op.create_table(
        "rollouts",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("cr_name", sa.String(253), nullable=True),
        sa.Column("cr_uid", sa.String(64), nullable=True),
        sa.Column("origin", sa.String(8), nullable=False),
        sa.Column("phase", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(64), nullable=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("from_version", sa.String(64), nullable=False),
        sa.Column("to_version", sa.String(64), nullable=False),
        sa.Column("started_at", TS, nullable=False),
        sa.Column("ended_at", TS, nullable=True),
        sa.Column("cohorts", sa.JSON(), nullable=False),
        sa.Column("current_step", sa.JSON(), nullable=True),
        sa.Column("action", sa.String(16), nullable=True),
        sa.Column("risk", sa.Float(), nullable=True),
        sa.Column("recommendation", sa.JSON(), nullable=True),
        sa.Column("hysteresis", sa.JSON(), nullable=True),
        sa.Column("status", sa.JSON(), nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
    )
    op.create_index("ix_rollouts_started", "rollouts", ["started_at", "id"])
    op.create_index("ix_rollouts_phase", "rollouts", ["phase"])
    op.create_index("ix_rollouts_cr", "rollouts", ["cr_name"])
    op.create_table(
        "rollout_steps",
        sa.Column("rollout_id", sa.String(32), primary_key=True),
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("node", sa.String(253), nullable=False),
        sa.Column("ts_start", TS, nullable=False),
        sa.Column("ts_end", TS, nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
    )
    op.create_index("ix_rollout_steps_rollout", "rollout_steps", ["rollout_id", "ts_start"])
    op.create_index("ix_rollout_steps_start", "rollout_steps", ["ts_start", "id"])
    op.create_table(
        "recommendations",
        sa.Column("seq", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("rollout_id", sa.String(32), nullable=False),
        sa.Column("ts", TS, nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("risk", sa.Float(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("since", TS, nullable=True),
        sa.Column("reasons", sa.JSON(), nullable=False),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_index("ux_recommendations_window", "recommendations", ["rollout_id", "ts"], unique=True)
    op.create_index("ix_detections_rollout", "detections", ["rollout_id", "ts"])


def downgrade() -> None:
    op.drop_index("ix_detections_rollout", table_name="detections")
    op.drop_index("ux_recommendations_window", table_name="recommendations")
    op.drop_table("recommendations")
    op.drop_index("ix_rollout_steps_start", table_name="rollout_steps")
    op.drop_index("ix_rollout_steps_rollout", table_name="rollout_steps")
    op.drop_table("rollout_steps")
    op.drop_index("ix_rollouts_cr", table_name="rollouts")
    op.drop_index("ix_rollouts_phase", table_name="rollouts")
    op.drop_index("ix_rollouts_started", table_name="rollouts")
    op.drop_table("rollouts")
