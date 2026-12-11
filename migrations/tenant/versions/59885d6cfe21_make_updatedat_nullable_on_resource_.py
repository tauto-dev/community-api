"""make updatedAt nullable on resource tables

Revision ID: 59885d6cfe21
Revises: fa22cfd44f43
Create Date: 2026-06-30 18:06:11.602634

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "59885d6cfe21"
down_revision: str | None = "fa22cfd44f43"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (table, column) pairs where updatedAt must be nullable
# (only set on UPDATE, never on INSERT — cannot have NOT NULL without DEFAULT)
_UPDATED_AT_COLUMNS = [
    ("credentials", "updatedAt"),
    ("hosts", "updatedAt"),
    ("inventories", "updatedAt"),
    ("kubernetes_clusters", "updated_at"),
    ("plays", "updatedAt"),
    ("projects", "updatedAt"),
]


def upgrade() -> None:
    for table, column in _UPDATED_AT_COLUMNS:
        op.alter_column(
            table,
            column,
            existing_type=sa.DateTime(timezone=True),
            nullable=True,
            existing_nullable=False,
        )


def downgrade() -> None:
    for table, column in _UPDATED_AT_COLUMNS:
        op.alter_column(
            table,
            column,
            existing_type=sa.DateTime(timezone=True),
            nullable=False,
            existing_nullable=True,
        )
