"""Remediation jobs and the provider-call audit log (data-formats §6, ADR-0005; Phase 3 track A1).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-16

`remediations`: one row per job; the id is also the suggestion id. The suggestion, validation
report and stored pack (ids, kinds, sources, metadata: no item texts) are JSON columns. Indexed by
finding and time (finding detail), state and time (limits and the stale-job sweep), and completion
time (timeline, retention).

`provider_calls`: one row per HTTP request sent to a provider, with the redacted prompt, its
sha256, the response, parameters, latency, tokens and cost. `seq` orders inserts; `id` is unique.
Both tables are pruned by `audit.retentionDays`.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision: str | None = "0002"
branch_labels: str | None = None
depends_on: str | None = None

TS = sa.String(32)


def upgrade() -> None:
    op.create_table(
        "remediations",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("finding_id", sa.String(32), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("grounded", sa.Boolean(), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("model", sa.String(256), nullable=False),
        sa.Column("prompt_version", sa.String(32), nullable=False),
        sa.Column("requested_by", sa.String(256), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column("owner", sa.String(128), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("valid", sa.Boolean(), nullable=True),
        sa.Column("suggestion", sa.JSON(), nullable=True),
        sa.Column("validation", sa.JSON(), nullable=True),
        sa.Column("pack", sa.JSON(), nullable=True),
        sa.Column("provider_calls", sa.Integer(), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.Column("started_at", TS, nullable=True),
        sa.Column("completed_at", TS, nullable=True),
    )
    op.create_index("ix_remediations_finding", "remediations", ["finding_id", "created_at"])
    op.create_index("ix_remediations_state", "remediations", ["state", "updated_at"])
    op.create_index("ix_remediations_completed", "remediations", ["completed_at", "id"])

    op.create_table(
        "provider_calls",
        sa.Column("seq", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("id", sa.String(32), nullable=False),
        sa.Column("ts", TS, nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("model", sa.String(256), nullable=False),
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("prompt_sha256", sa.String(64), nullable=False),
        sa.Column("prompt_redacted", sa.Text(), nullable=False),
        sa.Column("response", sa.Text(), nullable=True),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("error", sa.String(512), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("tokens_in", sa.Integer(), nullable=True),
        sa.Column("tokens_out", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column("suggestion_id", sa.String(32), nullable=True),
    )
    op.create_index("ux_provider_calls_id", "provider_calls", ["id"], unique=True)
    op.create_index("ix_provider_calls_ts", "provider_calls", ["ts", "id"])
    op.create_index("ix_provider_calls_suggestion", "provider_calls", ["suggestion_id"])


def downgrade() -> None:
    op.drop_index("ix_provider_calls_suggestion", table_name="provider_calls")
    op.drop_index("ix_provider_calls_ts", table_name="provider_calls")
    op.drop_index("ux_provider_calls_id", table_name="provider_calls")
    op.drop_table("provider_calls")
    op.drop_index("ix_remediations_completed", table_name="remediations")
    op.drop_index("ix_remediations_state", table_name="remediations")
    op.drop_index("ix_remediations_finding", table_name="remediations")
    op.drop_table("remediations")
