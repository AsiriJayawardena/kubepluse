"""Incidents: `last_logs`, what containers logged last before they restarted (data-formats §9, ADR-0014).

Revision ID: 0016
Revises: 0015
Create Date: 2027-01-01

- `incidents.last_logs` (JSON, nullable): at most 5 entries of masked log patterns. Null for incidents from
  before this revision, and read as an empty list.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision: str | None = "0015"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("incidents") as batch:
        batch.add_column(sa.Column("last_logs", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("incidents") as batch:
        batch.drop_column("last_logs")
