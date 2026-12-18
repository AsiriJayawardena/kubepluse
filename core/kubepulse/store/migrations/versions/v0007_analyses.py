"""Incident analyses: `analyses` and `provider_calls.analysis_id` (Phase 2 track I4).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-18

- `analyses`: one row per incident analysis job (data-formats §9 IncidentAnalysis; api.md "Incident
  analyses"). The id is also the analysis id. `prompt_sha256` is the pack hash a repeated request
  for the same evidence is matched on (indexed with the incident). The analysis, the answer checks
  and the stored pack (ids, kinds, sources, metadata: no item texts) are JSON columns. Indexed by
  incident and time, state and time (limits and the stale-job sweep), and completion time
  (retention).
- `provider_calls.analysis_id`: the analysis an audit record belongs to (`kind: incident_analysis`),
  indexed so a job's records can be counted and listed.

The analysis ids of an incident are rows of `incident_links` (kind `analysis`, revision 0006).
Finished analyses are pruned by `audit.retentionDays`, with their link.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision: str | None = "0006"
branch_labels: str | None = None
depends_on: str | None = None

TS = sa.String(32)


def upgrade() -> None:
    op.create_table(
        "analyses",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("incident_id", sa.String(32), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("outcome", sa.String(32), nullable=True),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("model", sa.String(256), nullable=False),
        sa.Column("prompt_version", sa.String(32), nullable=False),
        sa.Column("prompt_sha256", sa.String(64), nullable=False),
        sa.Column("requested_by", sa.String(256), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column("owner", sa.String(128), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("analysis", sa.JSON(), nullable=True),
        sa.Column("checks", sa.JSON(), nullable=True),
        sa.Column("pack", sa.JSON(), nullable=True),
        sa.Column("provider_calls", sa.Integer(), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.Column("started_at", TS, nullable=True),
        sa.Column("completed_at", TS, nullable=True),
    )
    op.create_index("ix_analyses_incident", "analyses", ["incident_id", "created_at"])
    op.create_index("ix_analyses_pack", "analyses", ["incident_id", "prompt_sha256"])
    op.create_index("ix_analyses_state", "analyses", ["state", "updated_at"])
    op.create_index("ix_analyses_completed", "analyses", ["completed_at", "id"])
    with op.batch_alter_table("provider_calls") as batch:
        batch.add_column(sa.Column("analysis_id", sa.String(32), nullable=True))
    op.create_index("ix_provider_calls_analysis", "provider_calls", ["analysis_id"])


def downgrade() -> None:
    op.drop_index("ix_provider_calls_analysis", table_name="provider_calls")
    with op.batch_alter_table("provider_calls") as batch:
        batch.drop_column("analysis_id")
    op.drop_index("ix_analyses_completed", table_name="analyses")
    op.drop_index("ix_analyses_state", table_name="analyses")
    op.drop_index("ix_analyses_pack", table_name="analyses")
    op.drop_index("ix_analyses_incident", table_name="analyses")
    op.drop_table("analyses")
