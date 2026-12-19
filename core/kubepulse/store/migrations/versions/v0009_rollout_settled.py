"""Rollouts: `settled_at` (review 2026-12-18, M2).

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-19

- `rollouts.settled_at` (nullable): when core first saw every node on an aborted rollout's
  `to_version` (data-formats §5, "A stored rollout is never detected again"). Until then, a detected
  start with the same versions continues that rollout and no second monitor is created. It is kept in
  the store only and never served by the API. Existing rows start with null, as if they had not
  settled; for a rollout that finished `Completed` the column is never read.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision: str | None = "0008"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("rollouts") as batch:
        batch.add_column(sa.Column("settled_at", sa.String(32), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("rollouts") as batch:
        batch.drop_column("settled_at")
