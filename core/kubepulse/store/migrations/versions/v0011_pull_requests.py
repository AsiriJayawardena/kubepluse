"""Pull-request mode: `remediations.pull_request` (Phase 3 track P1).

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-21

- `remediations.pull_request` (JSON, nullable): the remediation's PullRequest (data-formats §6;
  api.md "Pull requests"): its state (`creating`, `open`, `merged`, `closed`, `failed`), repository,
  branch, file, URL and the error of a failed attempt. Null until someone asks for a pull request,
  so existing rows need no backfill. It never holds the token, a response body or the redaction
  reverse map. It goes with its remediation when retention deletes the job.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision: str | None = "0010"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("remediations") as batch:
        batch.add_column(sa.Column("pull_request", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("remediations") as batch:
        batch.drop_column("pull_request")
