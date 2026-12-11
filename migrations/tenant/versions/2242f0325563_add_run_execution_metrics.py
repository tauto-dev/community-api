"""add run execution metrics

Revision ID: 2242f0325563
Revises: 29b32e3d2727
Create Date: 2026-04-26 22:21:14.500219

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "2242f0325563"
down_revision: str | None = "29b32e3d2727"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("runs", sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("runs", sa.Column("duration_seconds", sa.Float(), nullable=True))
    op.add_column("runs", sa.Column("queue_duration_seconds", sa.Float(), nullable=True))
    op.add_column("runs", sa.Column("execution_target", sa.String(length=16), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "execution_target")
    op.drop_column("runs", "queue_duration_seconds")
    op.drop_column("runs", "duration_seconds")
    op.drop_column("runs", "finished_at")
    op.drop_column("runs", "started_at")
