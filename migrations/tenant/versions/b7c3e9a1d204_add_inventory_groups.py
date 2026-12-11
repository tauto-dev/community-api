"""add inventory groups

Revision ID: b7c3e9a1d204
Revises: 3ad8a06f8ca0
Create Date: 2026-11-02 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7c3e9a1d204"
down_revision: str | None = "3ad8a06f8ca0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("inventories", sa.Column("groups", sa.Text(), server_default="", nullable=False))


def downgrade() -> None:
    op.drop_column("inventories", "groups")
