"""Detections: `evaluated_at` and `late` (data-formats §5 "Late windows"; S5, 2026-12-22).

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-22

- `detections.evaluated_at` (timestamp text, nullable): when core scored the window. Rows stored
  before this revision get their `created_at` (the insert time, which followed the scoring at once).
- `detections.late` (boolean, not null, default false): the window was skipped while the metrics
  store was unreachable and scored after it came back. Every earlier row was scored on time.
- `ix_detections_evaluated` on (`late`, `evaluated_at`): the incident controller reads the late
  detections scored in the last windows (`Store.recent_detections`).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision: str | None = "0012"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("detections") as batch:
        batch.add_column(sa.Column("evaluated_at", sa.String(32), nullable=True))
        batch.add_column(sa.Column("late", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.execute("UPDATE detections SET evaluated_at = created_at WHERE evaluated_at IS NULL")
    op.create_index("ix_detections_evaluated", "detections", ["late", "evaluated_at"])


def downgrade() -> None:
    op.drop_index("ix_detections_evaluated", table_name="detections")
    with op.batch_alter_table("detections") as batch:
        batch.drop_column("late")
        batch.drop_column("evaluated_at")
