"""add durable run log chunks

Revision ID: f6fbdffa2524
Revises: f4a1c2b3d5e6
Create Date: 2026-09-08 18:22:54.682733

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


# revision identifiers, used by Alembic.
revision: str = "f6fbdffa2524"
down_revision: Union[str, None] = "f4a1c2b3d5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Idempotent: a concurrent/aborted earlier run may have applied part of this
    # revision without advancing alembic_version (see c2d4e6f8a0b1 for the same
    # guard). Re-running must be a no-op, not a DuplicateColumn / DuplicateTable.
    bind = op.get_bind()
    inspector = inspect(bind)

    run_columns = {c["name"] for c in inspector.get_columns("runs")}
    if "playbook_started_at" not in run_columns:
        op.add_column(
            "runs", sa.Column("playbook_started_at", sa.DateTime(timezone=True), nullable=True)
        )

    if "run_log_chunks" in inspector.get_table_names():
        return
    op.create_table(
        "run_log_chunks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "run_id", sa.Integer(), sa.ForeignKey("runs.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("source", sa.String(192), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.UniqueConstraint("run_id", "source", "generation", "position"),
    )


def downgrade() -> None:
    raise RuntimeError(
        "Run log archives contain authoritative history; downgrade requires an export."
    )
