"""Add OIDC/SSO fields to users table

Revision ID: c4f8e1a2b3d5
Revises: 0264bd9cd7f2
Create Date: 2026-02-28

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4f8e1a2b3d5"
down_revision: str | None = "0264bd9cd7f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("oauth_provider", sa.String(32), nullable=True))
    op.add_column("users", sa.Column("oauth_provider_sub", sa.String(256), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "oauth_provider_sub")
    op.drop_column("users", "oauth_provider")
