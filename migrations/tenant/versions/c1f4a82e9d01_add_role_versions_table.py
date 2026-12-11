"""add role_versions table

Revision ID: c1f4a82e9d01
Revises: a3587badc3a6
Create Date: 2026-06-04 14:00:00.000000

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c1f4a82e9d01"
down_revision: str | None = "a3587badc3a6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "role_versions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("role_id", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("snapshot", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("changed_by", sa.String(64), nullable=False, server_default=""),
        sa.Column("changed_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["role_id"], ["roles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_role_versions_role_id", "role_versions", ["role_id"])


def downgrade() -> None:
    op.drop_index("ix_role_versions_role_id", table_name="role_versions")
    op.drop_table("role_versions")
