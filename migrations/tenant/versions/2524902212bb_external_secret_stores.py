"""External secret stores: credential types hashicorp_vault and
aws_secrets_manager, and the fields other credentials read from them.

Revision ID: 2524902212bb
Revises: 731aa9d1a612
Create Date: 2026-11-25 21:34:05.266935

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2524902212bb"
down_revision: Union[str, None] = "731aa9d1a612"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_NEW_TYPES = ("hashicorp_vault", "aws_secrets_manager")


def upgrade() -> None:
    # Unused in this transaction, so ADD VALUE may run in it (as for the cloud types).
    for value in _NEW_TYPES:
        op.execute(sa.text(f"ALTER TYPE credentialtype ADD VALUE IF NOT EXISTS '{value}'"))
    op.create_table(
        "credential_input_sources",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("credential_id", sa.Integer(), nullable=False),
        sa.Column("field", sa.String(length=32), nullable=False),
        sa.Column("source_credential_id", sa.Integer(), nullable=False),
        sa.Column("path", sa.String(length=512), nullable=False),
        sa.Column("key", sa.String(length=255), server_default="", nullable=False),
        sa.Column("version", sa.String(length=64), server_default="", nullable=False),
        sa.ForeignKeyConstraint(
            ["credential_id"],
            ["credentials.id"],
            name=op.f("credential_input_sources_credential_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_credential_id"],
            ["credentials.id"],
            name=op.f("credential_input_sources_source_credential_id_fkey"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("credential_input_sources_pkey")),
        sa.UniqueConstraint(
            "credential_id", "field", name=op.f("credential_input_sources_credential_id_field_key")
        ),
    )
    op.create_index(
        op.f("ix_credential_input_sources_credential_id"),
        "credential_input_sources",
        ["credential_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_credential_input_sources_source_credential_id"),
        "credential_input_sources",
        ["source_credential_id"],
        unique=False,
    )


def downgrade() -> None:
    # PostgreSQL cannot drop an enum value; the store types stay in credentialtype, unused.
    op.drop_index(
        op.f("ix_credential_input_sources_source_credential_id"),
        table_name="credential_input_sources",
    )
    op.drop_index(
        op.f("ix_credential_input_sources_credential_id"), table_name="credential_input_sources"
    )
    op.drop_table("credential_input_sources")
