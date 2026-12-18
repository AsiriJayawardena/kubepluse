"""Kubernetes Events store: `events` (Phase 2 track E1).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-19

- `events`: one row per episode of (`regarding`, `reason`, `reporting_controller`) (data-formats §10;
  api.md "Events"). `ts` is the latest occurrence and `first_seen` the earliest; `note` is the newest
  message, scrubbed of credentials before it is stored. `uids` maps each Event object counted in the
  row to `[count, last occurrence]` (at most 128), so a relist or a new leader's list never counts an
  object twice; it never leaves the store. `api_group`, `kind`, `namespace` and `name` are split from
  the `regarding` key for the API's filters.
- Indexes: (ts, id) for the list and retention, (first_seen, id) for timeline items, (regarding, ts)
  for one object's Events (merging, analysis packs) and (reason, ts) for the incident controller's
  signal reasons.

Rows whose `ts` is older than `collection.events.retentionDays` are pruned by the daily retention job.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision: str | None = "0007"
branch_labels: str | None = None
depends_on: str | None = None

TS = sa.String(32)


def upgrade() -> None:
    op.create_table(
        "events",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("ts", TS, nullable=False),
        sa.Column("first_seen", TS, nullable=False),
        sa.Column("regarding", sa.String(1024), nullable=False),
        sa.Column("api_group", sa.String(253), nullable=False),
        sa.Column("kind", sa.String(253), nullable=False),
        sa.Column("namespace", sa.String(253), nullable=False),
        sa.Column("name", sa.String(253), nullable=False),
        sa.Column("reason", sa.String(128), nullable=False),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("reporting_controller", sa.String(256), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("uids", sa.JSON(), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
    )
    op.create_index("ix_events_ts", "events", ["ts", "id"])
    op.create_index("ix_events_first_seen", "events", ["first_seen", "id"])
    op.create_index("ix_events_object", "events", ["regarding", "ts"])
    op.create_index("ix_events_reason", "events", ["reason", "ts"])


def downgrade() -> None:
    op.drop_index("ix_events_reason", table_name="events")
    op.drop_index("ix_events_object", table_name="events")
    op.drop_index("ix_events_first_seen", table_name="events")
    op.drop_index("ix_events_ts", table_name="events")
    op.drop_table("events")
