"""Host write operations used by ``tenant/routes/v1/hosts_mutations.py``."""

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shared.observability.logging import get_logger
from tenant.models.Credential import Credential
from tenant.models.Host import Host
from tenant.services.resource_versioning import record_version
from tenant.services.vars_yaml import require_vars_yaml
from tenant.utils.network_safety import validate_runtime_target

logger = get_logger(__name__)


def _get_host(db: Session, name: str) -> Host:
    host = db.query(Host).filter_by(name=name).first()
    if not host:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Host not found")
    return host


def _get_credential(db: Session, name: str) -> Credential:
    credential = db.query(Credential).filter_by(name=name).first()
    if not credential:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Given credential does not exist"
        )
    return credential


def _server_error(action: str) -> HTTPException:
    # Exception text can carry SQL or connection details; it goes to the log only.
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to {action} host"
    )


def create_host(
    db: Session,
    *,
    name: str,
    description: str,
    target: str,
    credential: str | None,
    environment: str,
    user: str,
) -> Host:
    if not name or not target:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Name and hostname or IP required"
        )
    validated_target = validate_runtime_target(target)

    if db.query(Host).filter_by(name=name).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Host already exists")

    host = Host(
        name=name,
        description=description,
        hostname=validated_target,
        ip=validated_target,
        environment=require_vars_yaml(environment),
        createdBy=user,
    )
    if credential:
        host.credential = _get_credential(db, credential)

    try:
        db.add(host)
        db.flush()
        record_version(db, host, "hosts", "create", user)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("host_service.create_failed", host=name)
        raise _server_error("create") from exc
    return host


def update_host(
    db: Session,
    name: str,
    *,
    new_name: str | None,
    description: str,
    target: str,
    credential: str | None,
    environment: str,
    user: str,
) -> Host:
    host = _get_host(db, name)

    if new_name and new_name != host.name:
        if db.query(Host).filter_by(name=new_name).first():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Host already exists")
        host.name = new_name

    host.description = description
    if target:
        validated_target = validate_runtime_target(target)
        host.hostname = validated_target
        host.ip = validated_target

    host.environment = require_vars_yaml(environment)
    if credential:
        host.credential = _get_credential(db, credential)
    host.updatedBy = user

    try:
        db.merge(host)
        db.flush()
        record_version(db, host, "hosts", "update", user)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Host already exists"
        ) from exc
    except Exception as exc:
        db.rollback()
        logger.exception("host_service.update_failed", host=name)
        raise _server_error("update") from exc
    return host


def delete_hosts(db: Session, names: list[str]) -> tuple[list[str], dict[str, str]]:
    deleted: list[str] = []
    errors: dict[str, str] = {}
    for name in names:
        host = db.query(Host).filter_by(name=name).first()
        if host is None:
            errors[name] = "Not found"
            continue
        try:
            db.delete(host)
            db.commit()
            deleted.append(name)
        except Exception:
            db.rollback()
            logger.exception("host_service.bulk_delete_failed", host=name)
            errors[name] = "Delete failed"
    return deleted, errors


def delete_host(db: Session, name: str) -> None:
    host = _get_host(db, name)
    try:
        db.delete(host)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("host_service.delete_failed", host=name)
        raise _server_error("delete") from exc
