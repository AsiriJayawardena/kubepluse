"""Initial findings store: assessments, findings, snapshots, audit (Phase 2, slice 1).

Revision ID: 0001
Revises:
Create Date: 2026-12-13

The change journal and incidents (data-formats §8 and §9) add their tables in later revisions.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None

TS = sa.String(32)


def upgrade() -> None:
    op.create_table(
        "assessments",
        sa.Column("id", sa.String(253), primary_key=True),
        sa.Column("uid", sa.String(64), nullable=True),
        sa.Column("target_version", sa.String(16), nullable=False),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("namespaces", sa.JSON(), nullable=False),
        sa.Column("include_readiness", sa.Boolean(), nullable=False),
        sa.Column("phase", sa.String(16), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("observed_generation", sa.Integer(), nullable=True),
        sa.Column("rerun_token", sa.String(256), nullable=True),
        sa.Column("runs", sa.Integer(), nullable=False),
        sa.Column("snapshot_id", sa.String(64), nullable=True),
        sa.Column("current_version", sa.String(32), nullable=True),
        sa.Column("kb_version", sa.String(128), nullable=True),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("coverage", sa.JSON(), nullable=True),
        sa.Column("errors", sa.JSON(), nullable=False),
        sa.Column("finding_ids", sa.JSON(), nullable=False),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.Column("started_at", TS, nullable=True),
        sa.Column("completed_at", TS, nullable=True),
    )
    op.create_index("ix_assessments_created", "assessments", ["created_at", "id"])

    op.create_table(
        "findings",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("kb_id", sa.String(128), nullable=False),
        sa.Column("phase", sa.String(16), nullable=False),
        sa.Column("category", sa.String(64), nullable=True),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("severity_rank", sa.Integer(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("object_api_version", sa.String(253), nullable=False),
        sa.Column("object_kind", sa.String(253), nullable=False),
        sa.Column("object_namespace", sa.String(253), nullable=False),
        sa.Column("object_name", sa.String(253), nullable=False),
        sa.Column("object_key", sa.String(1024), nullable=False),
        sa.Column("field", sa.String(512), nullable=True),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("remediation_hint", sa.Text(), nullable=True),
        sa.Column("sources", sa.JSON(), nullable=False),
        sa.Column("snapshot_id", sa.String(64), nullable=True),
        sa.Column("current_version", sa.String(32), nullable=True),
        sa.Column("target_version", sa.String(32), nullable=True),
        sa.Column("kb_version", sa.String(128), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("assessment_id", sa.String(253), nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("first_seen", TS, nullable=False),
        sa.Column("last_seen", TS, nullable=False),
        sa.Column("resolved_at", TS, nullable=True),
        sa.Column("history", sa.JSON(), nullable=False),
    )
    op.create_index("ix_findings_kb_id", "findings", ["kb_id"])
    op.create_index("ix_findings_object_key", "findings", ["object_key"])
    op.create_index("ix_findings_assessment_id", "findings", ["assessment_id"])
    op.create_index(
        "ix_findings_listing", "findings", ["status", "severity_rank", "kb_id", "object_key", "id"]
    )

    op.create_table(
        "snapshots",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("trigger", sa.String(32), nullable=False),
        sa.Column("collected_at", TS, nullable=False),
        sa.Column("path", sa.String(512), nullable=False),
        sa.Column("server_version", sa.String(64), nullable=True),
        sa.Column("object_count", sa.Integer(), nullable=False),
        sa.Column("nodefacts_count", sa.Integer(), nullable=False),
        sa.Column("resource_counts", sa.JSON(), nullable=False),
        sa.Column("node_versions", sa.JSON(), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_index("ix_snapshots_collected_at", "snapshots", ["collected_at"])

    op.create_table(
        "audit",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("ts", TS, nullable=False),
        sa.Column("actor", sa.String(256), nullable=False),
        sa.Column("action", sa.String(128), nullable=False),
        sa.Column("target", sa.String(512), nullable=True),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False),
    )
    op.create_index("ix_audit_ts", "audit", ["ts"])


def downgrade() -> None:
    op.drop_index("ix_audit_ts", table_name="audit")
    op.drop_table("audit")
    op.drop_index("ix_snapshots_collected_at", table_name="snapshots")
    op.drop_table("snapshots")
    op.drop_index("ix_findings_listing", table_name="findings")
    op.drop_index("ix_findings_assessment_id", table_name="findings")
    op.drop_index("ix_findings_object_key", table_name="findings")
    op.drop_index("ix_findings_kb_id", table_name="findings")
    op.drop_table("findings")
    op.drop_index("ix_assessments_created", table_name="assessments")
    op.drop_table("assessments")
