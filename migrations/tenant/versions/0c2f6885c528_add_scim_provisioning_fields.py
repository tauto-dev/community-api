"""add scim provisioning fields

Revision ID: 0c2f6885c528
Revises: f6fbdffa2524
Create Date: 2026-09-14 10:16:54.333095

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0c2f6885c528"
down_revision: Union[str, None] = "f6fbdffa2524"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "namespace_users",
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
            comment="False when soft-disabled (e.g. by SCIM deprovisioning); reversible",
        ),
    )
    op.alter_column("namespace_users", "is_active", server_default=None)

    op.add_column(
        "sso_connections",
        sa.Column(
            "scim_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
            comment="When true, this connection accepts SCIM 2.0 provisioning requests",
        ),
    )
    op.alter_column("sso_connections", "scim_enabled", server_default=None)
    op.add_column(
        "sso_connections",
        sa.Column(
            "scim_token", sa.Text(), nullable=True, comment="Fernet-encrypted SCIM bearer token"
        ),
    )


def downgrade() -> None:
    op.drop_column("sso_connections", "scim_token")
    op.drop_column("sso_connections", "scim_enabled")
    op.drop_column("namespace_users", "is_active")
