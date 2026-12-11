"""add connected-networks permission to admin role endpoints

Any admin role (name = 'admin') that does not already have a
``connected-networks`` key in its endpoints dict is upgraded to
``connected-networks: rwd`` so that existing admin users can access
the Connected Networks resource without re-seeding the namespace.

Revision ID: e1f2a3b4c5d6
Revises: d3e5f7a9b0c1
Create Date: 2026-06-29 00:00:00.000000
"""

from __future__ import annotations

import pickle

from alembic import op
from sqlalchemy import text

revision: str = "e1f2a3b4c5d6"
down_revision: str | None = "d3e5f7a9b0c1"
branch_labels = None
depends_on = None

_RESOURCE = "connected-networks"
_FULL = "rwd"


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        text("SELECT id, endpoints FROM roles WHERE name = 'admin' AND endpoints IS NOT NULL")
    ).fetchall()

    for row in rows:
        try:
            data = pickle.loads(bytes(row.endpoints))  # noqa: S301
        except Exception:
            continue

        if not isinstance(data, dict) or _RESOURCE in data:
            continue

        data[_RESOURCE] = _FULL
        conn.execute(
            text("UPDATE roles SET endpoints = :ep WHERE id = :id"),
            {"ep": pickle.dumps(data, protocol=pickle.HIGHEST_PROTOCOL), "id": row.id},
        )


def downgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        text("SELECT id, endpoints FROM roles WHERE name = 'admin' AND endpoints IS NOT NULL")
    ).fetchall()

    for row in rows:
        try:
            data = pickle.loads(bytes(row.endpoints))  # noqa: S301
        except Exception:
            continue

        if not isinstance(data, dict) or _RESOURCE not in data:
            continue

        del data[_RESOURCE]
        conn.execute(
            text("UPDATE roles SET endpoints = :ep WHERE id = :id"),
            {"ep": pickle.dumps(data, protocol=pickle.HIGHEST_PROTOCOL), "id": row.id},
        )
