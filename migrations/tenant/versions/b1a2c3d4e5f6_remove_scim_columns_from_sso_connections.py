"""Remove SCIM columns from sso_connections

SCIM was never used in production. Drop the two columns that were added
for it so the schema stays in sync with the application model.

Revision ID: b1a2c3d4e5f6
Revises: f3a9b1c7e4d8
Create Date: 2026-06-25 10:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "b1a2c3d4e5f6"
down_revision: str | None = "f3a9b1c7e4d8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("sso_connections", "scim_enabled")
    op.drop_column("sso_connections", "scim_token")


def downgrade() -> None:
    op.add_column("sso_connections", sa.Column("scim_token", sa.Text(), nullable=True))
    op.add_column(
        "sso_connections",
        sa.Column("scim_enabled", sa.Boolean(), nullable=False, server_default="false"),
    )
