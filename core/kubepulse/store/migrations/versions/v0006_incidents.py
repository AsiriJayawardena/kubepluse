"""Incidents: `incidents`, `incident_triggers` and `incident_links` (Phase 2 track I2).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-18

- `incidents`: one row per incident (data-formats §9), keyed by the deterministic §9 id. A re-open
  keeps the row. `namespace` is the entity key's namespace ("" for nodes and the cluster), for the
  API's filter; `trigger_count` lets the list answer without reading the triggers.
- `incident_triggers`: the §9 triggers, keyed by (incident id, kind, ref).
- `incident_links`: linked changes, linked findings and analysis ids, keyed by (incident id, kind,
  ref), with `position` keeping each list's §9 order; indexed by (kind, ref) so the incidents of a
  change or a finding can be found.

Resolved incidents (with their triggers and links) are pruned by `incidents.retentionDays`.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision: str | None = "0005"
branch_labels: str | None = None
depends_on: str | None = None

TS = sa.String(32)


def upgrade() -> None:
    op.create_table(
        "incidents",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("entity_kind", sa.String(16), nullable=False),
        sa.Column("entity_key", sa.String(1024), nullable=False),
        sa.Column("namespace", sa.String(253), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("opened_at", TS, nullable=False),
        sa.Column("resolved_at", TS, nullable=True),
        sa.Column("reopened_at", TS, nullable=True),
        sa.Column("last_signal_at", TS, nullable=True),
        sa.Column("likely_cause", sa.Text(), nullable=False),
        sa.Column("cause", sa.JSON(), nullable=False),
        sa.Column("affected", sa.JSON(), nullable=False),
        sa.Column("during_rollout", sa.String(64), nullable=True),
        sa.Column("trigger_count", sa.Integer(), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
    )
    op.create_index("ix_incidents_opened", "incidents", ["opened_at", "id"])
    op.create_index("ix_incidents_state", "incidents", ["state", "opened_at"])
    op.create_index("ix_incidents_entity", "incidents", ["entity_key", "opened_at"])
    op.create_index("ix_incidents_resolved", "incidents", ["resolved_at"])
    op.create_index("ix_incidents_reopened", "incidents", ["reopened_at"])
    op.create_table(
        "incident_triggers",
        sa.Column("incident_id", sa.String(32), primary_key=True),
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("ref", sa.String(1024), primary_key=True),
        sa.Column("ts", TS, nullable=False),
    )
    op.create_index("ix_incident_triggers_incident", "incident_triggers", ["incident_id", "ts"])
    op.create_table(
        "incident_links",
        sa.Column("incident_id", sa.String(32), primary_key=True),
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("ref", sa.String(64), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    op.create_index("ix_incident_links_ref", "incident_links", ["kind", "ref"])


def downgrade() -> None:
    op.drop_index("ix_incident_links_ref", table_name="incident_links")
    op.drop_table("incident_links")
    op.drop_index("ix_incident_triggers_incident", table_name="incident_triggers")
    op.drop_table("incident_triggers")
    op.drop_index("ix_incidents_reopened", table_name="incidents")
    op.drop_index("ix_incidents_resolved", table_name="incidents")
    op.drop_index("ix_incidents_entity", table_name="incidents")
    op.drop_index("ix_incidents_state", table_name="incidents")
    op.drop_index("ix_incidents_opened", table_name="incidents")
    op.drop_table("incidents")
