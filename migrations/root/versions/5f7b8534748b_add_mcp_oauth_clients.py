"""Add MCP OAuth clients and grant columns on api_tokens

Revision ID: 5f7b8534748b
Revises: a8d1f3c5e7b9
Create Date: 2026-10-08 14:21:02.293077

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5f7b8534748b"
down_revision: str | None = "a8d1f3c5e7b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "oauth_clients",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("client_id", sa.String(length=64), nullable=False),
        sa.Column("client_name", sa.String(length=255), nullable=False),
        sa.Column("info_encrypted", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("oauth_clients_pkey")),
        sa.UniqueConstraint("client_id", name=op.f("oauth_clients_client_id_key")),
    )
    op.add_column("api_tokens", sa.Column("oauth_client_id", sa.String(length=64), nullable=True))
    op.add_column(
        "api_tokens", sa.Column("refresh_token_hash", sa.String(length=256), nullable=True)
    )
    op.create_unique_constraint(
        op.f("api_tokens_refresh_token_hash_key"), "api_tokens", ["refresh_token_hash"]
    )
    op.create_foreign_key(
        op.f("api_tokens_oauth_client_id_fkey"),
        "api_tokens",
        "oauth_clients",
        ["oauth_client_id"],
        ["client_id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("api_tokens_oauth_client_id_fkey"), "api_tokens", type_="foreignkey")
    op.drop_constraint(op.f("api_tokens_refresh_token_hash_key"), "api_tokens", type_="unique")
    op.drop_column("api_tokens", "refresh_token_hash")
    op.drop_column("api_tokens", "oauth_client_id")
    op.drop_table("oauth_clients")
