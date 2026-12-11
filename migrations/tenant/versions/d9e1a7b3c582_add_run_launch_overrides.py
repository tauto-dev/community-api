"""add run launch overrides

Revision ID: d9e1a7b3c582
Revises: c4d8f2a6e913
Create Date: 2026-11-02 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d9e1a7b3c582"
down_revision: str | None = "c4d8f2a6e913"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "runs", sa.Column("launch_overrides", sa.Text(), server_default="", nullable=False)
    )


def downgrade() -> None:
    op.drop_column("runs", "launch_overrides")
