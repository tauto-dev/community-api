"""add termination_reason to runs

Revision ID: b7c419d2ef03
Revises: a6973713ca8b
Create Date: 2026-08-31 11:20:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7c419d2ef03"
down_revision: str | None = "a6973713ca8b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Nullable with no server_default and no backfill on purpose: NULL means
    # "ended normally, or predates this column". Historical runs keep telling
    # their story through the log text, which the UI still falls back to.
    op.add_column("runs", sa.Column("termination_reason", sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "termination_reason")
