"""add environment fields to hosts and inventories

Revision ID: 29b32e3d2727
Revises: 0ad3846b84a5
Create Date: 2026-04-03 23:23:53.022078

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "29b32e3d2727"
down_revision: str | None = "0ad3846b84a5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "hosts", sa.Column("environment", sa.String(length=4096), nullable=False, server_default="")
    )
    op.add_column(
        "inventories",
        sa.Column("environment", sa.String(length=4096), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("inventories", "environment")
    op.drop_column("hosts", "environment")
