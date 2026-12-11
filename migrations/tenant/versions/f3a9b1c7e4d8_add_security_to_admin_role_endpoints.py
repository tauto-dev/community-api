"""add 'security' resource to role endpoints

Adds the new 'security' permission resource type (introduced alongside
the dedicated TOTP/security-policy permission system) to existing roles.

- Any role that currently has ``namespace: "rwd"`` (i.e. admin roles) also
  gets ``security: "rwd"`` so they retain full access after the upgrade.
- Stale ``versions`` keys are also cleaned up from any roles that still
  carry them (belt-and-suspenders on top of the earlier d2e4f6a8b0c2
  migration).

Revision ID: f3a9b1c7e4d8
Revises: d2e4f6a8b0c2
Create Date: 2026-06-08 10:00:00.000000
"""

from __future__ import annotations

import pickle

from alembic import op
from sqlalchemy import text

# revision identifiers, used by Alembic.
revision: str = "f3a9b1c7e4d8"
down_revision: str | None = "d2e4f6a8b0c2"
branch_labels = None
depends_on = None


def _upgrade_endpoints(raw_bytes: bytes) -> bytes | None:
    """Add ``security:rwd`` to admin roles; strip stale ``versions`` key.

    Returns re-pickled bytes when anything changed, None otherwise.
    """
    try:
        data = pickle.loads(raw_bytes)
    except Exception:
        return None

    if not isinstance(data, dict):
        return None

    changed = False

    # Strip stale versions key (belt-and-suspenders)
    if "versions" in data:
        del data["versions"]
        changed = True

    # Grant security:rwd to any role that has namespace admin rights
    if "security" not in data and "namespace" in data:
        ns_perm: str = data.get("namespace", "")
        if "d" in ns_perm or ("r" in ns_perm and "w" in ns_perm):
            data["security"] = "rwd"
            changed = True

    if not changed:
        return None

    return pickle.dumps(data, protocol=pickle.HIGHEST_PROTOCOL)


def upgrade() -> None:
    conn = op.get_bind()

    rows = conn.execute(
        text("SELECT id, endpoints FROM roles WHERE endpoints IS NOT NULL")
    ).fetchall()

    for row in rows:
        new_bytes = _upgrade_endpoints(bytes(row.endpoints))
        if new_bytes is not None:
            conn.execute(
                text("UPDATE roles SET endpoints = :ep WHERE id = :id"),
                {"ep": new_bytes, "id": row.id},
            )


def downgrade() -> None:
    """Remove 'security' key from role endpoints (best-effort)."""
    conn = op.get_bind()

    rows = conn.execute(
        text("SELECT id, endpoints FROM roles WHERE endpoints IS NOT NULL")
    ).fetchall()

    for row in rows:
        try:
            data = pickle.loads(bytes(row.endpoints))
        except Exception:
            continue

        if not isinstance(data, dict) or "security" not in data:
            continue

        del data["security"]
        conn.execute(
            text("UPDATE roles SET endpoints = :ep WHERE id = :id"),
            {"ep": pickle.dumps(data, protocol=pickle.HIGHEST_PROTOCOL), "id": row.id},
        )
