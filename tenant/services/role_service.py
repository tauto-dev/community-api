"""Role write operations used by ``tenant/routes/v1/roles_mutations.py``.

The built-in ``admin`` role can never be deleted and always keeps ``roles:rw``,
so a namespace cannot lock itself out of role management.
"""

import json
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from shared.models.Role import Role
from shared.observability.logging import get_logger
from shared.security.delegation import ensure_can_grant
from shared.security.permissions import normalize_role_endpoints
from tenant.services.resource_versioning import record_version

logger = get_logger(__name__)
PROTECTED_ROLE_NAMES = {"admin"}
PROTECTED_ROLE_FLOORS: dict[str, dict[str, str]] = {
    "admin": {"roles": "rw"},
}


def is_protected_role_name(role_name: str) -> bool:
    return (role_name or "").strip().lower() in PROTECTED_ROLE_NAMES


def _enforce_protected_role_floor(role_name: str, endpoints: dict[str, str]) -> None:
    floor = PROTECTED_ROLE_FLOORS.get((role_name or "").strip().lower())
    if not floor:
        return
    for resource, required_flags in floor.items():
        current = endpoints.get(resource, "")
        missing = [f for f in required_flags if f not in current]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Cannot remove '{resource}' access ({''.join(missing)}) from the "
                    f"built-in '{role_name}' role — this would permanently lock out "
                    "role management for this namespace."
                ),
            )


def _normalize(raw: Any) -> dict[str, str]:
    try:
        return normalize_role_endpoints(raw)
    except ValueError as e:
        # Validation message written by normalize_role_endpoints for the user.
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


def _get_role(db: Session, name: str) -> Role:
    role = db.query(Role).filter_by(name=name).first()
    if not role:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")
    return role


def _server_error(action: str) -> HTTPException:
    # Exception text can carry SQL or connection details; it goes to the log only.
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to {action} role"
    )


def create_role(
    db: Session,
    *,
    name: str,
    description: str,
    endpoints: str,
    user: str,
    grantable: dict[str, str],
) -> Role:
    if not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Role name required")
    try:
        raw = json.loads(endpoints)
    except (json.JSONDecodeError, TypeError):
        raw = {}  # create is lenient: bad JSON means "no access"
    endpoints_object = _normalize(raw)
    ensure_can_grant(endpoints_object, grantable)

    if db.query(Role).filter_by(name=name).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Role already exists")

    role = Role(name=name, description=description, endpoints=endpoints_object, createdBy=user)
    try:
        db.add(role)
        db.flush()
        record_version(db, role, "roles", "create", user)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("role_service.create_failed", role=name)
        raise _server_error("create") from exc
    return role


def update_role(
    db: Session,
    name: str,
    *,
    description: str,
    endpoints: str,
    user: str,
    grantable: dict[str, str],
) -> Role:
    try:
        raw = json.loads(endpoints)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid json data"
        ) from exc
    endpoints_object = _normalize(raw)

    role = _get_role(db, name)
    role.description = description
    if endpoints:
        _enforce_protected_role_floor(role.name, endpoints_object)
        ensure_can_grant(endpoints_object, grantable, already=_normalize(role.endpoints or {}))
        role.endpoints = endpoints_object
    role.updatedBy = user

    try:
        db.merge(role)
        db.flush()
        record_version(db, role, "roles", "update", user)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("role_service.update_failed", role=name)
        raise _server_error("update") from exc
    return role


def delete_roles(db: Session, names: list[str]) -> tuple[list[str], dict[str, str]]:
    deleted: list[str] = []
    errors: dict[str, str] = {}
    for name in names:
        if is_protected_role_name(name):
            errors[name] = "Cannot delete built-in role"
            continue
        role = db.query(Role).filter_by(name=name).first()
        if role is None:
            errors[name] = "Not found"
            continue
        try:
            db.delete(role)
            db.commit()
            deleted.append(name)
        except Exception:
            db.rollback()
            logger.exception("role_service.bulk_delete_failed", role=name)
            errors[name] = "Delete failed"
    return deleted, errors


def delete_role(db: Session, name: str) -> None:
    role = _get_role(db, name)
    if is_protected_role_name(role.name):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Cannot delete built-in role"
        )
    try:
        db.delete(role)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("role_service.delete_failed", role=name)
        raise _server_error("delete") from exc


def delete_all_roles(db: Session) -> None:
    roles = db.query(Role).all()
    if not roles:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="No roles found in database"
        )
    for role in roles:
        if is_protected_role_name(role.name):
            continue
        try:
            db.delete(role)
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.exception("role_service.delete_failed", role=role.name)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to delete role {role.name}",
            ) from exc
