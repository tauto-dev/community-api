"""Add connected_network_fk to plays

Links plays to an optional connected network (VPN config) so the
playbook runner can inject the VPN sidecar for that run.

Revision ID: d3e5f7a9b0c1
Revises: c2d4e6f8a0b1
Create Date: 2026-06-29 00:01:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "d3e5f7a9b0c1"
down_revision: str | None = "c2d4e6f8a0b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "plays",
        sa.Column("connected_network_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_plays_connected_network_id",
        "plays",
        "connected_networks",
        ["connected_network_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_plays_connected_network_id", "plays", type_="foreignkey")
    op.drop_column("plays", "connected_network_id")
