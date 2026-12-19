"""Runtime settings overrides: `settings_overrides` (Phase 4 API track).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-19

- `settings_overrides`: one row per configuration key overridden through `PUT /api/v1/settings`
  (config.md "Runtime overrides"; api.md "Settings"). `key` is the dotted camelCase path
  (`remediation.mode`), `value` wraps the value as `{"v": value}` so a JSON null stays distinct from
  SQL NULL, and `updated_at`, `updated_by` and `request_id` say who set it. Only the keys config.md
  lists are ever written, and none of them holds a credential. The audit action of each change is
  written to `audit` in the same transaction.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision: str | None = "0009"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "settings_overrides",
        sa.Column("key", sa.String(128), primary_key=True),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.String(32), nullable=False),
        sa.Column("updated_by", sa.String(256), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("settings_overrides")
