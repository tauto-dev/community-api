"""add run host results and scm revision

Revision ID: f7a2c4e6b815
Revises: e3f5b8c1d7a6
Create Date: 2026-11-02 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f7a2c4e6b815"
down_revision: str | None = "e3f5b8c1d7a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "runs", sa.Column("scm_revision", sa.String(length=64), server_default="", nullable=False)
    )
    op.create_table(
        "run_host_results",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("host", sa.String(length=255), nullable=False),
        sa.Column("ok", sa.Integer(), nullable=False),
        sa.Column("changed", sa.Integer(), nullable=False),
        sa.Column("failed", sa.Integer(), nullable=False),
        sa.Column("unreachable", sa.Integer(), nullable=False),
        sa.Column("skipped", sa.Integer(), nullable=False),
        sa.Column("rescued", sa.Integer(), nullable=False),
        sa.Column("ignored", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "host", name="uq_run_host_results_run_id_host"),
    )
    op.create_index(
        op.f("ix_run_host_results_run_id"), "run_host_results", ["run_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_run_host_results_run_id"), table_name="run_host_results")
    op.drop_table("run_host_results")
    op.drop_column("runs", "scm_revision")
