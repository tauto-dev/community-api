"""data: backfill admin role endpoints with all current resource types

When new resource types are added to ROLE_RESOURCE_TYPES, existing admin roles
in tenant databases are not automatically updated. This migration ensures the
admin role always has full `rwd` access to every registered resource type.

Any resource already present in admin's endpoints is preserved as-is; only
missing resources are added with `rwd` permissions.

Revision ID: a3587badc3a6
Revises: fff7befad2db
Create Date: 2026-06-04 12:00:00.000000

"""

import pickle
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text

# revision identifiers, used by Alembic.
revision: str = "a3587badc3a6"
down_revision: str | None = "8009d016b509"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Canonical list of all resource types that the admin role must cover.
# Keep this in sync with shared.security.permissions.ROLE_RESOURCE_TYPES.
EXPECTED_RESOURCES: list[str] = [
    "projects",
    "credentials",
    "hosts",
    "inventories",
    "plays",
    "runs",
    "roles",
    "namespace_users",
    "statistics",
    "sso",
    "cluster",
    "versions",
    "topology",
    "namespace",
]

FULL_PERMISSION = "rwd"


def _deserialize_endpoints(raw: bytes | None) -> dict:
    """Safely deserialize a PickleType endpoints value."""
    if raw is None:
        return {}
    try:
        return pickle.loads(raw)  # noqa: S301 – internal migration use only
    except Exception:
        return {}


def _serialize_endpoints(endpoints: dict) -> bytes:
    return pickle.dumps(endpoints, protocol=2)


def upgrade() -> None:
    conn = op.get_bind()

    # Check if the roles table exists (defensive — some DBs may be at an early revision)
    inspector = sa.inspect(conn)
    if "roles" not in inspector.get_table_names():
        return

    rows = conn.execute(text("SELECT id, endpoints FROM roles WHERE name = 'admin'")).fetchall()

    for row in rows:
        role_id: int = row[0]
        current_endpoints = _deserialize_endpoints(row[1])

        updated = False
        for resource in EXPECTED_RESOURCES:
            if resource not in current_endpoints:
                current_endpoints[resource] = FULL_PERMISSION
                updated = True

        if updated:
            conn.execute(
                text("UPDATE roles SET endpoints = :ep WHERE id = :id"),
                {"ep": _serialize_endpoints(current_endpoints), "id": role_id},
            )


def downgrade() -> None:
    # Removing permissions from admin is potentially destructive — no-op on downgrade.
    pass
