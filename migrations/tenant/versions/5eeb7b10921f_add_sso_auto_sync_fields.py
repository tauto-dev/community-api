"""add sso auto-sync fields

Revision ID: 5eeb7b10921f
Revises: 0c2f6885c528
Create Date: 2026-09-23 16:11:30.691930

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "5eeb7b10921f"
down_revision: Union[str, None] = "0c2f6885c528"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# NOTE: autogenerate also surfaced ~10 unrelated pre-existing drift ops on
# other tables (connected_networks, hosts, inventories, kubernetes_clusters,
# plays, role_versions, runs) — real drift between the ORM models and this
# dev DB, but not something this migration (or task) touches. Trimmed down
# to only the sso_connections columns this task actually adds.


def upgrade() -> None:
    op.add_column(
        "sso_connections",
        sa.Column(
            "auto_sync_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
            comment="Run Sync Users automatically on a fixed interval in the "
            "background, independent of login-time sync and the manual Sync button",
        ),
    )
    op.alter_column("sso_connections", "auto_sync_enabled", server_default=None)

    op.add_column(
        "sso_connections",
        sa.Column(
            "last_auto_sync_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="When the background auto-sync sweep last ran this connection",
        ),
    )


def downgrade() -> None:
    op.drop_column("sso_connections", "last_auto_sync_at")
    op.drop_column("sso_connections", "auto_sync_enabled")
