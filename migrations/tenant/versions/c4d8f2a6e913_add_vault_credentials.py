"""add vault credentials

Revision ID: c4d8f2a6e913
Revises: b7c3e9a1d204
Create Date: 2026-11-02 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4d8f2a6e913"
down_revision: str | None = "b7c3e9a1d204"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # PostgreSQL 12+ allows this in a transaction; the value is not used below.
    op.execute(sa.text("ALTER TYPE credentialtype ADD VALUE IF NOT EXISTS 'vault'"))
    op.add_column("plays", sa.Column("vault_credential_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_plays_vault_credential_id",
        "plays",
        "credentials",
        ["vault_credential_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_plays_vault_credential_id", "plays", type_="foreignkey")
    op.drop_column("plays", "vault_credential_id")
    # PostgreSQL cannot drop an enum value; 'vault' stays in credentialtype, unused.
