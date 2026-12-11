"""repair createdAt and other timestamp server defaults on resource tables

Revision ID: fa22cfd44f43
Revises: 882496dd698e
Create Date: 2026-06-30 15:44:24.212024

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "fa22cfd44f43"
down_revision: str | None = "882496dd698e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (table, column) pairs that need DEFAULT now() restored
_TIMESTAMP_COLUMNS = [
    ("credentials", "createdAt"),
    ("hosts", "createdAt"),
    ("inventories", "createdAt"),
    ("plays", "createdAt"),
    ("projects", "createdAt"),
    ("roles", "createdAt"),
    ("kubernetes_clusters", "created_at"),
    ("runs", "runnedAt"),
    ("run_resource_snapshots", "captured_at"),
    ("sso_connections", "created_at"),
]


def upgrade() -> None:
    for table, column in _TIMESTAMP_COLUMNS:
        op.alter_column(
            table,
            column,
            existing_type=postgresql.TIMESTAMP(),
            server_default=sa.text("now()"),
            existing_nullable=False,
        )


def downgrade() -> None:
    for table, column in _TIMESTAMP_COLUMNS:
        op.alter_column(
            table,
            column,
            existing_type=postgresql.TIMESTAMP(),
            server_default=None,
            existing_nullable=False,
        )
