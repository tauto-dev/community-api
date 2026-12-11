"""
Versions routes for tenant API.

Generic version history endpoints for namespace-scoped resources:
credentials, hosts, inventories, plays, and projects.

Endpoints:
  GET  /api/versions/{resource_type}/{name}                         - list versions
  GET  /api/versions/{resource_type}/{name}/{revision}              - get version detail
  POST /api/versions/{resource_type}/{name}/{revision}/restore      - restore to revision
"""

from fastapi import APIRouter, HTTPException, Query, status

from shared.database.session import get_db_session
from shared.observability.logging import get_logger
from shared.web.schemas import DataResponse
from tenant.schemas.versions import RestoreResponse, VersionListResponse, VersionOut
from tenant.services.resource_versioning import (
    get_latest_revision,
    get_version,
    list_versions,
    record_version,
)
from tenant.utils.auth_context import NamespaceAuth

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/versions", tags=["versions"])

# Maps resource_type path param → (ORM model class, table name)
_RESOURCE_REGISTRY: dict[str, tuple] = {}


def _get_registry():
    """Lazy-load to avoid circular imports."""
    if _RESOURCE_REGISTRY:
        return _RESOURCE_REGISTRY

    from shared.models.Role import Role
    from tenant.models.ConnectedNetwork import ConnectedNetwork
    from tenant.models.Credential import Credential
    from tenant.models.Host import Host
    from tenant.models.Inventory import Inventory
    from tenant.models.Play import Play
    from tenant.models.Project import Project

    _RESOURCE_REGISTRY.update(
        {
            "connected-networks": (ConnectedNetwork, "connected-networks"),
            "credentials": (Credential, "credentials"),
            "hosts": (Host, "hosts"),
            "inventories": (Inventory, "inventories"),
            "plays": (Play, "plays"),
            "projects": (Project, "projects"),
            "roles": (Role, "roles"),
        }
    )
    return _RESOURCE_REGISTRY


# Fields that should not be overwritten during restore
_RESTORE_SKIP_FIELDS = {
    "id",
    "createdAt",
    "createdBy",
    "updatedAt",
    "updatedBy",
    "credential_id",
    "project_id",
    "inventory_id",
}

# Credential fields that are masked in snapshots and must not be restored
_CREDENTIAL_SENSITIVE = {"password", "root_password", "key", "token"}
_MASKED_VALUE = "••••••••"


def _validate_resource_type(resource_type: str):
    registry = _get_registry()
    if resource_type not in registry:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid resource type '{resource_type}'. Allowed: {', '.join(registry.keys())}",
        )
    return registry[resource_type]


def _has_target_permission(ctx: NamespaceAuth, resource_type: str, flag: str) -> bool:
    """Check role permission flags on the target resource (e.g. plays, hosts)."""
    for role in ctx.user.roles:
        endpoints = role.endpoints or {}
        if flag in endpoints.get(resource_type, ""):
            return True
    return False


@router.get("/{resource_type}/{name}", response_model=VersionListResponse)
def list_resource_versions(
    resource_type: str,
    name: str,
    ctx: NamespaceAuth,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    include_snapshot: bool = Query(False),
):
    """List all versions for a resource, newest first."""
    model_cls, table_name = _validate_resource_type(resource_type)

    for db in get_db_session(ctx.namespace):
        resource = db.query(model_cls).filter_by(name=name).first()
        if not resource:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"{resource_type[:-1].capitalize()} not found",
            )

        versions, total = list_versions(
            db,
            table_name,
            resource.id,
            page=page,
            page_size=page_size,
            include_snapshot=include_snapshot,
        )
        current_revision = get_latest_revision(db, table_name, resource.id)

        return {
            "data": versions,
            "meta": {
                "total_count": total,
                "page": page,
                "page_size": page_size,
                "resource_name": name,
                "resource_type": resource_type,
                "current_revision": current_revision,
                "can_restore": _has_target_permission(ctx, resource_type, "w"),
            },
        }


@router.get("/{resource_type}/{name}/{revision}", response_model=DataResponse[VersionOut])
def get_resource_version(
    resource_type: str,
    name: str,
    revision: int,
    ctx: NamespaceAuth,
):
    """Get a specific version by revision number."""
    model_cls, table_name = _validate_resource_type(resource_type)

    for db in get_db_session(ctx.namespace):
        resource = db.query(model_cls).filter_by(name=name).first()
        if not resource:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"{resource_type[:-1].capitalize()} not found",
            )

        version = get_version(db, table_name, resource.id, revision)
        if not version:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Revision {revision} not found",
            )

        return {"data": version}


@router.post("/{resource_type}/{name}/{revision}/restore", response_model=RestoreResponse)
def restore_resource_version(
    resource_type: str,
    name: str,
    revision: int,
    ctx: NamespaceAuth,
):
    """
    Restore a resource to the state captured in a specific revision.

    This creates a NEW revision (append-only) with action='restore'.
    It never mutates historical version records.
    """
    model_cls, table_name = _validate_resource_type(resource_type)

    for db in get_db_session(ctx.namespace):
        resource = db.query(model_cls).filter_by(name=name).first()
        if not resource:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"{resource_type[:-1].capitalize()} not found",
            )

        version = get_version(db, table_name, resource.id, revision)
        if not version:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Revision {revision} not found",
            )

        snapshot = version["snapshot"]

        # Apply snapshot fields to resource
        for col in resource.__table__.columns:
            col_name = col.name
            if col_name in _RESTORE_SKIP_FIELDS:
                continue
            if col_name not in snapshot:
                continue
            # Never restore masked credential values
            if resource_type == "credentials" and col_name in _CREDENTIAL_SENSITIVE:
                if snapshot[col_name] == _MASKED_VALUE:
                    continue
            # Never restore the masked VPN config placeholder (config is always
            # masked in snapshots — restoring it would overwrite the real
            # encrypted config with the literal placeholder string)
            if resource_type == "connected-networks" and col_name == "config":
                if snapshot[col_name] == _MASKED_VALUE:
                    continue
            setattr(resource, col_name, snapshot[col_name])

        # Restore relationship references from snapshot
        if resource_type == "plays":
            from tenant.models.Inventory import Inventory
            from tenant.models.Project import Project

            if "inventory" in snapshot and snapshot["inventory"]:
                inv = db.query(Inventory).filter_by(name=snapshot["inventory"]).first()
                resource.inventory = inv
            if "project" in snapshot and snapshot["project"]:
                proj = db.query(Project).filter_by(name=snapshot["project"]).first()
                resource.project = proj

        if resource_type in ("hosts", "projects") and "credential" in snapshot:
            from tenant.models.Credential import Credential

            if snapshot["credential"]:
                cred = db.query(Credential).filter_by(name=snapshot["credential"]).first()
                resource.credential = cred
            else:
                resource.credential = None

        if resource_type == "inventories" and "hosts" in snapshot:
            from tenant.models.Host import Host

            host_names = snapshot.get("hosts", [])
            if isinstance(host_names, list):
                hosts = db.query(Host).filter(Host.name.in_(host_names)).all()
                resource.hosts = hosts

        resource.updatedBy = ctx.user.name

        try:
            db.merge(resource)
            # Record a new version with action='restore'
            new_rev = record_version(db, resource, table_name, "restore", ctx.user.name)
            db.commit()
        except Exception:
            # Full error goes to the log only; the client gets no internals.
            logger.exception(
                "resource.restore_failed",
                resource_type=resource_type,
                name=name,
                revision=revision,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to restore",
            ) from None

        return {
            "message": f"Restored {resource_type[:-1]} '{name}' to revision {revision}",
            "data": {"revision": new_rev, "restored_from": revision},
        }
