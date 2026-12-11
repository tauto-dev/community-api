"""Add KPI rollup tables for the admin console

Revision ID: e5b8d3f0a2c4
Revises: d4a7c2e9f1b3
Create Date: 2026-10-01

- ``kpi_namespace_daily``: per namespace per UTC day, run counts by outcome,
  execution seconds by target, queue/duration percentiles and abnormal
  termination reasons, folded from each tenant database by the admin KPI
  rollup.
- ``kpi_platform_daily``: daily snapshot of user totals and namespaces by
  lifecycle state, which have no history of their own.

Both are derived data; dropping them loses only what the rollup can recompute
(``admin.cli kpi-backfill``), except platform snapshots of past days.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "e5b8d3f0a2c4"
down_revision: str | None = "d4a7c2e9f1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "kpi_namespace_daily",
        sa.Column("namespace_name", sa.String(length=64), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("runs_total", sa.Integer(), nullable=False),
        sa.Column("runs_succeeded", sa.Integer(), nullable=False),
        sa.Column("runs_failed", sa.Integer(), nullable=False),
        sa.Column("runs_other", sa.Integer(), nullable=False),
        sa.Column("seconds_nomeus", sa.Float(), nullable=False),
        sa.Column("seconds_customer", sa.Float(), nullable=False),
        sa.Column("queue_p50", sa.Float(), nullable=True),
        sa.Column("queue_p95", sa.Float(), nullable=True),
        sa.Column("duration_p95", sa.Float(), nullable=True),
        sa.Column("termination_reasons", _JSON, nullable=False),
        sa.Column("hosts_count", sa.Integer(), nullable=True),
        sa.Column(
            "computed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("namespace_name", "day", name="kpi_namespace_daily_pkey"),
    )
    op.create_index("ix_kpi_namespace_daily_day", "kpi_namespace_daily", ["day"])
    op.create_table(
        "kpi_platform_daily",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("users_total", sa.Integer(), nullable=False),
        sa.Column("users_verified", sa.Integer(), nullable=False),
        sa.Column("namespaces_by_state", _JSON, nullable=False),
        sa.Column(
            "computed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("day", name="kpi_platform_daily_pkey"),
    )


def downgrade() -> None:
    op.drop_table("kpi_platform_daily")
    op.drop_index("ix_kpi_namespace_daily_day", table_name="kpi_namespace_daily")
    op.drop_table("kpi_namespace_daily")
