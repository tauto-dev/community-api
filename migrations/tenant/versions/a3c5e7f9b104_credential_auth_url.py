"""credential auth_url

SSO token URL on Galaxy credentials, for Red Hat's hosted Automation Hub.

Revision ID: a3c5e7f9b104
Revises: e1f3a5c7b902
Create Date: 2026-11-23 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a3c5e7f9b104"
down_revision: str | None = "e1f3a5c7b902"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "credentials",
        sa.Column("auth_url", sa.String(length=512), server_default="", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("credentials", "auth_url")
