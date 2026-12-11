"""Add connected_networks table

Stores VPN connection configurations per namespace. Each record maps to
a VPN provider (tailscale, wireguard, openvpn, protonvpn) and holds
Fernet-encrypted JSON config. Plays reference this table via FK.

Revision ID: c2d4e6f8a0b1
Revises: b1a2c3d4e5f6
Create Date: 2026-06-29 00:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect
from sqlalchemy.dialects import postgresql

revision: str = "c2d4e6f8a0b1"
down_revision: str | None = "b1a2c3d4e5f6"
branch_labels = None
depends_on = None

_ENUM_NAME = "connectednetworktype"
_ENUM_VALUES = ("tailscale", "wireguard", "openvpn", "protonvpn")


def upgrade() -> None:
    # Use a DO block so the enum creation is idempotent even if the type was
    # committed by a previously aborted migration run.
    op.execute(
        sa.text(f"""
        DO $$ BEGIN
            CREATE TYPE {_ENUM_NAME} AS ENUM {str(tuple(_ENUM_VALUES))};
        EXCEPTION WHEN duplicate_object THEN null;
        END $$
    """)
    )

    bind = op.get_bind()
    if "connected_networks" not in inspect(bind).get_table_names():
        op.create_table(
            "connected_networks",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(64), nullable=False),
            sa.Column("description", sa.String(1024), nullable=False, server_default=""),
            sa.Column(
                "type",
                postgresql.ENUM(*_ENUM_VALUES, name=_ENUM_NAME, create_type=False),
                nullable=False,
            ),
            sa.Column("config", sa.Text(), nullable=True),
            sa.Column("createdBy", sa.String(64), nullable=False, server_default=""),
            sa.Column(
                "createdAt",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.Column("updatedBy", sa.String(64), nullable=False, server_default=""),
            sa.Column("updatedAt", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("name"),
        )


def downgrade() -> None:
    op.drop_table("connected_networks")
    postgresql.ENUM(name=_ENUM_NAME).drop(op.get_bind(), checkfirst=True)
