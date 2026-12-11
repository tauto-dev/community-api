"""Remove protonvpn from connectednetworktype enum

ProtonVPN support was dropped — supported VPN providers are now
tailscale, wireguard and openvpn only. PostgreSQL cannot remove a value
from an enum in place, so the type is recreated without 'protonvpn' and
the column is retyped through text.

Revision ID: e7a1c9d2b3f4
Revises: 59885d6cfe21
Create Date: 2026-07-07
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "e7a1c9d2b3f4"
down_revision: str | None = "59885d6cfe21"
branch_labels = None
depends_on = None

_ENUM_NAME = "connectednetworktype"
_OLD_VALUES = ("tailscale", "wireguard", "openvpn", "protonvpn")
_NEW_VALUES = ("tailscale", "wireguard", "openvpn")


def _recreate_enum(values: tuple[str, ...]) -> None:
    op.execute(sa.text(f"ALTER TYPE {_ENUM_NAME} RENAME TO {_ENUM_NAME}_old"))
    op.execute(sa.text(f"CREATE TYPE {_ENUM_NAME} AS ENUM {str(tuple(values))}"))
    op.execute(
        sa.text(
            "ALTER TABLE connected_networks"
            f' ALTER COLUMN "type" TYPE {_ENUM_NAME}'
            f' USING "type"::text::{_ENUM_NAME}'
        )
    )
    op.execute(sa.text(f"DROP TYPE {_ENUM_NAME}_old"))


def upgrade() -> None:
    # Any leftover protonvpn networks cannot survive the narrowed enum.
    op.execute(sa.text("DELETE FROM connected_networks WHERE \"type\" = 'protonvpn'"))
    _recreate_enum(_NEW_VALUES)


def downgrade() -> None:
    _recreate_enum(_OLD_VALUES)
