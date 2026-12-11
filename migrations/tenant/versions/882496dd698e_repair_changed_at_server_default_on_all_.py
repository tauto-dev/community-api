"""repair changed_at server default on all version tables

Revision ID: 882496dd698e
Revises: e1f2a3b4c5d6
Create Date: 2026-06-30 15:24:00.940045

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "882496dd698e"
down_revision: str | None = "e1f2a3b4c5d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_VERSION_TABLES = [
    "credential_versions",
    "host_versions",
    "inventory_versions",
    "play_versions",
    "project_versions",
]


def upgrade() -> None:
    for table in _VERSION_TABLES:
        op.alter_column(
            table,
            "changed_at",
            existing_type=sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            existing_nullable=False,
        )


def downgrade() -> None:
    for table in _VERSION_TABLES:
        op.alter_column(
            table,
            "changed_at",
            existing_type=sa.DateTime(timezone=True),
            server_default=None,
            existing_nullable=False,
        )
