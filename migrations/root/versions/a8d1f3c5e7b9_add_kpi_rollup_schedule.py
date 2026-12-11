"""Add the KPI rollup work queue

Revision ID: a8d1f3c5e7b9
Revises: f6c9e1a3b5d7
Create Date: 2026-10-05

``kpi_rollup_schedule``: one row per namespace with the time its rollup is
next due. Admin replicas claim due rows with ``FOR UPDATE SKIP LOCKED`` and
lease them by pushing ``next_run_at`` forward, replacing one advisory lock per
namespace held for a whole pass. Additive; the rollup fills it itself.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a8d1f3c5e7b9"
down_revision: str | None = "f6c9e1a3b5d7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "kpi_rollup_schedule",
        sa.Column("namespace_name", sa.String(length=64), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("failure_count", sa.Integer(), nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("namespace_name", name="kpi_rollup_schedule_pkey"),
    )
    op.create_index("ix_kpi_rollup_schedule_next_run_at", "kpi_rollup_schedule", ["next_run_at"])


def downgrade() -> None:
    op.drop_index("ix_kpi_rollup_schedule_next_run_at", table_name="kpi_rollup_schedule")
    op.drop_table("kpi_rollup_schedule")
