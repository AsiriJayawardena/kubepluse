"""Remediations: `tries`, every answer of the model with its checks (data-formats §6 "Second try").

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-31

- `remediations.tries` (JSON, nullable): one entry per question to the model, with its Suggestion and its
  ValidationReport. `suggestion` and `validation` stay those of the answer that counts. Null for jobs from
  before this revision, which asked once.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision: str | None = "0014"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("remediations") as batch:
        batch.add_column(sa.Column("tries", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("remediations") as batch:
        batch.drop_column("tries")
