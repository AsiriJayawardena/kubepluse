"""Incidents: planned maintenance (data-formats §9, Lifecycle "Planned maintenance"; option A, 2026-12-22).

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-22

- `incidents.during_maintenance` (boolean, not null, default false): the incident's signals started
  during planned maintenance on its nodes. It backs `GET /incidents?maintenance=true|false`.
- `incidents.maintenance` (JSON, nullable): the §9 `maintenance` object `{node, change_id, manager,
  since, until, rollout_id}`; null for every incident stored before this revision, which were never
  tagged, so existing rows need no backfill beyond the default.

The flag is true exactly when the object is set; the store writes both from the §9 document.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision: str | None = "0011"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("incidents") as batch:
        batch.add_column(
            sa.Column("during_maintenance", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch.add_column(sa.Column("maintenance", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("incidents") as batch:
        batch.drop_column("maintenance")
        batch.drop_column("during_maintenance")
