"""add enabled to kubernetes_clusters

Revision ID: a1b2c3d4e5f6
Revises: 541b85a41695
Create Date: 2026-05-02 18:51:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a1b2c3d4e5f6"
down_revision: str | None = "541b85a41695"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "kubernetes_clusters",
        sa.Column(
            "enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
            comment="When False, jobs fall back to the Nomeus app cluster",
        ),
    )


def downgrade() -> None:
    op.drop_column("kubernetes_clusters", "enabled")
