"""strip 'versions' key from role endpoints

The 'versions' resource type is being removed from TENANT_RESOURCE_TYPES.
Version history access is derived from the underlying resource's read
permission (already enforced by resolve_permission_blueprints in auth.py),
so 'versions' as a configurable permission key was dead configuration.

This migration strips the 'versions' key from any existing role's endpoints
dict. The data is stored as Python pickle (PickleType column), so we use
Python to load, mutate, and re-serialise each affected row.

Revision ID: d2e4f6a8b0c2
Revises: c1f4a82e9d01
Create Date: 2026-06-05 18:00:00.000000
"""

from __future__ import annotations

import pickle

from alembic import op
from sqlalchemy import text

# revision identifiers, used by Alembic.
revision: str = "d2e4f6a8b0c2"
down_revision: str | None = "c1f4a82e9d01"
branch_labels = None
depends_on = None

_KEYS_TO_REMOVE = {"versions"}


def _strip_keys(raw_bytes: bytes) -> bytes | None:
    """Remove dead permission keys from a pickled endpoints dict.

    Returns the re-pickled bytes if anything changed, None otherwise.
    """
    try:
        data = pickle.loads(raw_bytes)
    except Exception:
        return None

    if not isinstance(data, dict):
        return None

    if not any(k in data for k in _KEYS_TO_REMOVE):
        return None

    cleaned = {k: v for k, v in data.items() if k not in _KEYS_TO_REMOVE}
    return pickle.dumps(cleaned, protocol=pickle.HIGHEST_PROTOCOL)


def upgrade() -> None:
    conn = op.get_bind()

    rows = conn.execute(
        text("SELECT id, endpoints FROM roles WHERE endpoints IS NOT NULL")
    ).fetchall()

    for row_id, raw in rows:
        if raw is None:
            continue

        if isinstance(raw, memoryview):
            raw = bytes(raw)
        elif not isinstance(raw, bytes):
            continue

        new_bytes = _strip_keys(raw)
        if new_bytes is not None:
            conn.execute(
                text("UPDATE roles SET endpoints = :ep WHERE id = :rid"),
                {"ep": new_bytes, "rid": row_id},
            )


def downgrade() -> None:
    # Not reversible — the 'versions' key was dead configuration.
    # A downgrade would re-introduce meaningless data with no functional benefit.
    pass
