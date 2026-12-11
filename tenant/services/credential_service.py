"""Credential write operations used by ``tenant/routes/v1/credentials_mutations.py``.

Secrets are Fernet-encrypted before they reach the database and are never logged.
"""

import json

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shared.crypto.fernet import cipher_for_session
from shared.observability.logging import get_logger
from tenant.models.Credential import (
    SECRET_STORE_TYPES,
    Credential,
    CredentialInputSource,
    CredentialType,
)
from tenant.schemas.credentials import MASKED_VALUE
from tenant.services.cloud_credentials import CLOUD_FIELDS, cloud_inputs
from tenant.services.resource_versioning import record_version

logger = get_logger(__name__)

SERVER_SECRETS = ("password", "root_password", "key")
GIT_SECRETS = ("token",)
VAULT_SECRETS = ("password",)
GALAXY_SECRETS = ("token",)


def _parse_type(value: str) -> CredentialType:
    try:
        return CredentialType(value)
    except ValueError as exc:
        allowed = ", ".join(t.value for t in CredentialType)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid credential type. Must be one of: {allowed}",
        ) from exc


def _secret_fields(cred_type: CredentialType) -> tuple[str, ...]:
    if cred_type == CredentialType.SERVER:
        return SERVER_SECRETS
    if cred_type == CredentialType.GIT:
        return GIT_SECRETS
    if cred_type == CredentialType.VAULT:
        return VAULT_SECRETS
    if cred_type == CredentialType.GALAXY:
        return GALAXY_SECRETS
    if cred_type in CLOUD_FIELDS:
        return CLOUD_FIELDS[cred_type].secrets
    return ()


def _inputs(cred_type: CredentialType, values: dict[str, str] | None, validate_certs: bool) -> dict:
    try:
        return cloud_inputs(cred_type, values or {}, validate_certs)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc


def _galaxy_url(cred_type: CredentialType, url: str) -> str:
    """The server URL a galaxy or Vault credential needs; other types keep none."""
    if cred_type not in (CredentialType.GALAXY, CredentialType.HASHICORP_VAULT):
        return ""
    if not url:
        kind = "Galaxy" if cred_type == CredentialType.GALAXY else "Vault"
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"A {kind} credential needs the server URL",
        )
    return url


def input_sources_out(credential: Credential) -> list[dict]:
    """A credential's input sources as responses show them (no secret in them)."""
    return [
        {
            "field": s.field,
            "source": s.source.name if s.source else None,
            "path": s.path,
            "key": s.key,
            "version": s.version,
        }
        for s in credential.input_sources
    ]


def _input_sources(
    db: Session, cred_type: CredentialType, raw: str | None, own: str
) -> list[CredentialInputSource] | None:
    """The input sources *raw* (form JSON) asks for; None keeps the current ones."""
    if raw is None:
        return None

    def invalid(detail: str) -> HTTPException:
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail)

    try:
        items = json.loads(raw) if raw.strip() else []
    except ValueError as exc:
        raise invalid("input_sources is not JSON") from exc
    if not isinstance(items, list) or len(items) > 8:
        raise invalid("input_sources is a list of at most 8 fields")
    if items and cred_type in SECRET_STORE_TYPES:
        raise invalid("A secret store can't read its own secrets from another store")
    allowed = _secret_fields(cred_type)
    sources: list[CredentialInputSource] = []
    for item in items:
        if not isinstance(item, dict):
            raise invalid("Each input source is an object")
        field = str(item.get("field", ""))
        if field not in allowed:
            raise invalid(f"{field or '?'} is not a secret field of a {cred_type.value} credential")
        if any(s.field == field for s in sources):
            raise invalid(f"{field} is read from a store twice")
        path = str(item.get("path", "")).strip()
        if not path or len(path) > 512:
            raise invalid(f"{field}: the secret's path is required (512 characters at most)")
        store_name = str(item.get("source", ""))
        store = db.query(Credential).filter_by(name=store_name).first()
        if store is None or store.type not in SECRET_STORE_TYPES or store.name == own:
            raise invalid(f"{field}: '{store_name}' is not a secret store credential")
        source = CredentialInputSource(
            field=field,
            source_credential_id=store.id,
            path=path,
            key=str(item.get("key", "") or "")[:255],
            version=str(item.get("version", "") or "")[:64],
        )
        sources.append(source)
    return sources


def get_credential_or_404(db: Session, name: str) -> Credential:
    return _get_credential(db, name)


def _get_credential(db: Session, name: str) -> Credential:
    credential = db.query(Credential).filter_by(name=name).first()
    if not credential:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Credential not found")
    return credential


def _server_error(action: str) -> HTTPException:
    # Exception text can carry SQL or connection details; it goes to the log only.
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"Failed to {action} credential",
    )


def create_credential(
    db: Session,
    *,
    name: str,
    credential_type: str,
    description: str,
    username: str,
    secrets: dict[str, str],
    user: str,
    url: str = "",
    auth_url: str = "",
    inputs: dict[str, str] | None = None,
    validate_certs: bool = True,
    input_sources: str | None = None,
) -> Credential:
    if not name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Credential name required"
        )
    cred_type = _parse_type(credential_type)
    if db.query(Credential).filter_by(name=name).first():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Credential already exists"
        )

    server_url = _galaxy_url(cred_type, url)
    cloud = _inputs(cred_type, inputs, validate_certs)
    sources = _input_sources(db, cred_type, input_sources, name) or []
    cipher = cipher_for_session(db)  # this namespace's data key
    # Every secret column, so a new type's secrets are never dropped here.
    encrypted = {
        field: "" for field in dict.fromkeys(SERVER_SECRETS + GIT_SECRETS + GALAXY_SECRETS)
    }
    for field in _secret_fields(cred_type):
        if secrets.get(field):
            encrypted[field] = cipher.encrypt(secrets[field].encode()).decode()

    logger.debug(
        "credential_service.creating",
        name=name,
        type=cred_type.value,
        user=user,
        **{f"has_{field}": bool(value) for field, value in encrypted.items()},
    )
    credential = Credential(
        name=name,
        type=cred_type,
        description=description,
        username=username,
        url=server_url,
        auth_url=auth_url if cred_type == CredentialType.GALAXY else "",
        inputs=cloud,
        input_sources=sources,
        createdBy=user,
        **encrypted,
    )
    try:
        db.add(credential)
        db.flush()
        record_version(db, credential, "credentials", "create", user)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("credential_service.create_failed", name=name)
        raise _server_error("create") from exc
    return credential


def update_credential(
    db: Session,
    name: str,
    *,
    new_name: str | None,
    credential_type: str,
    description: str,
    username: str,
    secrets: dict[str, str],
    user: str,
    url: str = "",
    auth_url: str = "",
    inputs: dict[str, str] | None = None,
    validate_certs: bool = True,
    input_sources: str | None = None,
) -> Credential:
    credential = _get_credential(db, name)

    if new_name and new_name != credential.name:
        if db.query(Credential).filter_by(name=new_name).first():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Credential already exists"
            )
        credential.name = new_name

    if credential_type:
        new_type = _parse_type(credential_type)
        if new_type != credential.type:
            # Secrets of the old type make no sense for the new one.
            for field in _secret_fields(credential.type):
                setattr(credential, field, "")
            credential.type = new_type

    credential.description = description
    credential.username = username
    # Where a store's secret is sent: changing it needs the secret again (below).
    old_target = (credential.url, dict(credential.inputs or {}))
    credential.url = _galaxy_url(credential.type, url)
    credential.auth_url = auth_url if credential.type == CredentialType.GALAXY else ""
    credential.inputs = _inputs(credential.type, inputs, validate_certs)
    sources = _input_sources(db, credential.type, input_sources, credential.name)
    if sources is not None:
        credential.input_sources = sources

    # Empty or masked values mean "leave the stored secret alone".
    cipher = cipher_for_session(db)  # this namespace's data key
    changed = {
        field: value
        for field in _secret_fields(credential.type)
        if (value := secrets.get(field, "")) and value != MASKED_VALUE
    }
    # Repointing a store (or a Galaxy server) at another address would send it
    # the saved secrets: whoever changes the address types the secret again, and
    # every secret not typed again is dropped so none reaches the new address.
    retargets = credential.type in (*SECRET_STORE_TYPES, CredentialType.GALAXY)
    if retargets and (credential.url, dict(credential.inputs or {})) != old_target:
        if not changed:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Enter the secret again when you change where this credential sends it",
            )
        for field in set(_secret_fields(credential.type)) - changed.keys():
            setattr(credential, field, "")
    for field, value in changed.items():
        setattr(credential, field, cipher.encrypt(value.encode()).decode())

    logger.debug(
        "credential_service.updating",
        name=name,
        type=credential.type.value,
        user=user,
        **{f"set_{field}": field in changed for field in SERVER_SECRETS + GIT_SECRETS},
    )
    credential.updatedBy = user

    try:
        db.merge(credential)
        db.flush()
        record_version(db, credential, "credentials", "update", user)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Credential already exists"
        ) from exc
    except Exception as exc:
        db.rollback()
        logger.exception("credential_service.update_failed", name=name)
        raise _server_error("update") from exc
    return credential


def _store_in_use(db: Session, credential: Credential) -> str:
    """Why a secret store can't be deleted ("" when it can)."""
    users = (
        db.query(Credential.name)
        .join(CredentialInputSource, CredentialInputSource.credential_id == Credential.id)
        .filter(CredentialInputSource.source_credential_id == credential.id)
        .distinct()
        .all()
    )
    if not users:
        return ""
    return "Still read by: " + ", ".join(sorted(name for (name,) in users))


def delete_credentials(db: Session, names: list[str]) -> tuple[list[str], dict[str, str]]:
    deleted: list[str] = []
    errors: dict[str, str] = {}
    for name in names:
        credential = db.query(Credential).filter_by(name=name).first()
        if credential is None:
            errors[name] = "Not found"
            continue
        if in_use := _store_in_use(db, credential):
            errors[name] = in_use
            continue
        try:
            db.delete(credential)
            db.commit()
            deleted.append(name)
        except Exception:
            db.rollback()
            logger.exception("credential_service.bulk_delete_failed", name=name)
            errors[name] = "Delete failed"
    return deleted, errors


def delete_credential(db: Session, name: str) -> None:
    credential = _get_credential(db, name)
    if in_use := _store_in_use(db, credential):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=in_use)
    try:
        db.delete(credential)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("credential_service.delete_failed", name=name)
        raise _server_error("delete") from exc
