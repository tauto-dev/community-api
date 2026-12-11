"""
Resource Versioning Service

Provides snapshot-based version history for namespace-scoped resources.
Each mutation (create / update / restore) records a full JSON snapshot
with a monotonically incrementing revision number.

All operations run inside the caller's DB session so they participate
in the same transaction boundary.
"""

from __future__ import annotations

import json
from datetime import datetime
from enum import Enum
from typing import Any

from sqlalchemy import func as sa_func
from sqlalchemy import select
from sqlalchemy.orm import Session

from shared.observability.logging import get_logger
from tenant.models.ResourceVersion import (
    ConnectedNetworkVersion,
    CredentialVersion,
    HostVersion,
    InventoryVersion,
    PlayVersion,
    ProjectVersion,
    RoleVersion,
)

logger = get_logger(__name__)

# Maps resource table name → version model class
_VERSION_MODEL_MAP: dict[str, Any] = {
    "connected-networks": ConnectedNetworkVersion,
    "credentials": CredentialVersion,
    "hosts": HostVersion,
    "inventories": InventoryVersion,
    "plays": PlayVersion,
    "projects": ProjectVersion,
    "roles": RoleVersion,
}

# Maps resource table name → FK column name on the version model
_FK_COLUMN_MAP: dict[str, str] = {
    "connected-networks": "connected_network_id",
    "credentials": "credential_id",
    "hosts": "host_id",
    "inventories": "inventory_id",
    "plays": "play_id",
    "projects": "project_id",
    "roles": "role_id",
}

# Sensitive credential fields that must stay encrypted in snapshots
_CREDENTIAL_MASKED_FIELDS = {"password", "root_password", "key", "token"}
_MASKED_VALUE = "••••••••"


def _snapshot_resource(
    resource: Any,
    resource_type: str,
    *,
    exclude: set[str] | None = None,
) -> dict:
    """Build a JSON-serializable snapshot dict from an ORM resource."""
    exclude = exclude or set()
    data: dict[str, Any] = {}

    for col in resource.__table__.columns:
        if col.name in exclude:
            continue
        value = getattr(resource, col.name)
        if isinstance(value, datetime):
            value = value.isoformat()
        elif isinstance(value, Enum):
            value = value.value
        data[col.name] = value

    # Capture relationship names for context
    mapper = getattr(resource.__class__, "__mapper__", None)
    if mapper:
        for rel_name in mapper.relationships.keys():  # noqa: SIM118 — SQLAlchemy ImmutableProperties iterates over objects, not strings
            if rel_name in exclude:
                continue
            rel_value = getattr(resource, rel_name, None)
            if rel_value is None:
                continue
            if isinstance(rel_value, list):
                data[rel_name] = [
                    item.name if hasattr(item, "name") else item.id for item in rel_value
                ]
            elif hasattr(rel_value, "name"):
                data[rel_name] = rel_value.name

    # Remove raw FK ID columns that are already represented by a named relationship.
    # e.g. keep `inventory: "my-inventory"`, drop `inventory_id: 1`.
    for key in list(data.keys()):
        if key.endswith("_id"):
            rel_name = key[:-3]
            if rel_name in data:
                del data[key]

    # Mask sensitive credential fields (store ciphertext indicator, never plaintext)
    if resource_type == "credentials":
        for field in _CREDENTIAL_MASKED_FIELDS:
            if field in data and data[field]:
                data[field] = _MASKED_VALUE

    # Mask decrypted VPN config (the `config` property returns plaintext)
    if resource_type == "connected-networks" and data.get("config"):
        data["config"] = _MASKED_VALUE

    return data


def _next_revision(db: Session, version_cls: Any, fk_col: str, resource_id: int) -> int:
    """Return the next revision number for a given resource."""
    current_max = (
        db.query(sa_func.max(version_cls.revision))
        .filter(getattr(version_cls, fk_col) == resource_id)
        .scalar()
    )
    return (current_max or 0) + 1


def record_version(
    db: Session,
    resource: Any,
    resource_type: str,
    action: str,
    changed_by: str | None,
    *,
    exclude: set[str] | None = None,
) -> int:
    """
    Record a new version snapshot for a resource.

    Returns the new revision number.
    """
    version_cls = _VERSION_MODEL_MAP.get(resource_type)
    fk_col = _FK_COLUMN_MAP.get(resource_type)
    if not version_cls or not fk_col:
        logger.warning(
            "resource_versioning.no_version_model_resource_type", resource_type=resource_type
        )
        return 0

    resource_id = resource.id
    # Two concurrent edits would read the same max(revision). Locking the
    # resource row (held until the caller commits) serializes them; SQLite
    # ignores FOR UPDATE, and the unique constraint backs this up.
    # Column-only select: no eager joins, which Postgres refuses under FOR UPDATE.
    model = type(resource)
    db.execute(select(model.id).where(model.id == resource_id).with_for_update())
    revision = _next_revision(db, version_cls, fk_col, resource_id)
    snapshot = _snapshot_resource(resource, resource_type, exclude=exclude)

    version = version_cls(
        **{fk_col: resource_id},
        revision=revision,
        action=action,
        snapshot=json.dumps(snapshot, default=str),
        changed_by=changed_by,
    )
    db.add(version)
    return revision


def list_versions(
    db: Session,
    resource_type: str,
    resource_id: int,
    *,
    page: int = 1,
    page_size: int = 20,
    include_snapshot: bool = False,
) -> tuple[list[dict], int]:
    """
    List versions for a resource, newest first.

    Returns (versions_list, total_count).
    """
    version_cls = _VERSION_MODEL_MAP.get(resource_type)
    fk_col = _FK_COLUMN_MAP.get(resource_type)
    if not version_cls or not fk_col:
        return [], 0

    query: Any = db.query(version_cls).filter(getattr(version_cls, fk_col) == resource_id)
    total = query.count()
    rows = (
        query.order_by(version_cls.changed_at.desc())
        .limit(page_size)
        .offset((page - 1) * page_size)
        .all()
    )

    versions = []
    for row in rows:
        version_data = {
            "id": row.id,
            "revision": row.revision,
            "action": row.action,
            "changed_by": row.changed_by,
            "changed_at": row.changed_at.isoformat() if row.changed_at else None,
        }
        if include_snapshot:
            version_data["snapshot"] = json.loads(row.snapshot) if row.snapshot else {}
        versions.append(version_data)
    return versions, total


def get_version(
    db: Session,
    resource_type: str,
    resource_id: int,
    revision: int,
) -> dict | None:
    """Get a specific version by revision number."""
    version_cls = _VERSION_MODEL_MAP.get(resource_type)
    fk_col = _FK_COLUMN_MAP.get(resource_type)
    if not version_cls or not fk_col:
        return None

    row = (
        db.query(version_cls)
        .filter(
            getattr(version_cls, fk_col) == resource_id,
            version_cls.revision == revision,
        )
        .first()
    )
    if not row:
        return None

    return {
        "id": row.id,
        "revision": row.revision,
        "action": row.action,
        "snapshot": json.loads(row.snapshot) if row.snapshot else {},
        "changed_by": row.changed_by,
        "changed_at": row.changed_at.isoformat() if row.changed_at else None,
    }


def get_latest_revision(
    db: Session,
    resource_type: str,
    resource_id: int,
) -> int | None:
    """Return the latest revision number for a resource, or None."""
    version_cls = _VERSION_MODEL_MAP.get(resource_type)
    fk_col = _FK_COLUMN_MAP.get(resource_type)
    if not version_cls or not fk_col:
        return None

    return (
        db.query(sa_func.max(version_cls.revision))
        .filter(getattr(version_cls, fk_col) == resource_id)
        .scalar()
    )
