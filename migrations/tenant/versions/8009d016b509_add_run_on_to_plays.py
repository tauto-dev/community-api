"""add run_on to plays

Revision ID: 8009d016b509
Revises: a1b2c3d4e5f6
Create Date: 2026-05-03 23:52:25.172817

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8009d016b509"
down_revision: str | None = "a1b2c3d4e5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "plays", sa.Column("run_on", sa.String(length=16), nullable=False, server_default="auto")
    )


def downgrade() -> None:
    op.drop_column("plays", "run_on")
