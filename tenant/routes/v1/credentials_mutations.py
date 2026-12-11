"""
Credentials routes for tenant API — create, update, delete and actions.

Reads (list/detail) live in ``credentials.py``; the write logic lives in
``tenant/services/credential_service.py``.
"""

from typing import Annotated

from fastapi import APIRouter, Form, status
from pydantic import BaseModel

from shared.database.session import get_db_session
from shared.web.schemas import (
    BulkDeleteRequest,
    BulkDeleteResponse,
    DataResponse,
    MessageResponse,
    NamedMessageResponse,
)
from tenant.schemas.credentials import (
    CredentialCreateForm,
    CredentialForm,
    CredentialUpdateForm,
)
from tenant.services import credential_service
from tenant.utils.auth_context import NamespaceAuth


class InputSourceCheck(BaseModel):
    field: str
    ok: bool
    error: str = ""


router = APIRouter(prefix="/api/v1/credentials", tags=["credentials"])


def _secrets(data: CredentialForm) -> dict[str, str]:
    return {
        "password": data.password,
        "root_password": data.root_password,
        "key": data.key,
        "token": data.token,
    }


def _inputs(data: CredentialForm) -> dict[str, str]:
    return {
        "tenant": data.tenant,
        "subscription": data.subscription,
        "project": data.project,
        "host": data.host,
        "namespace": data.namespace,
        "auth_mount": data.auth_mount,
        "kv_mount": data.kv_mount,
        "region": data.region,
    }


@router.post("", response_model=NamedMessageResponse, status_code=status.HTTP_201_CREATED)
def create_credential(ctx: NamespaceAuth, data: Annotated[CredentialCreateForm, Form()]):
    """Create a new credential."""
    for db in get_db_session(ctx.namespace):
        credential_service.create_credential(
            db,
            name=data.name,
            credential_type=data.type,
            description=data.description,
            username=data.username,
            secrets=_secrets(data),
            user=ctx.user.name or "",
            url=data.url,
            auth_url=data.auth_url,
            inputs=_inputs(data),
            validate_certs=data.validate_certs,
            input_sources=data.input_sources,
        )
    return {"message": "Credential created", "name": data.name}


@router.post("/{name}", response_model=MessageResponse, status_code=status.HTTP_201_CREATED)
def update_credential(name: str, ctx: NamespaceAuth, data: Annotated[CredentialUpdateForm, Form()]):
    """Update a credential."""
    for db in get_db_session(ctx.namespace):
        credential_service.update_credential(
            db,
            name,
            new_name=data.name,
            credential_type=data.type,
            description=data.description,
            username=data.username,
            secrets=_secrets(data),
            user=ctx.user.name or "",
            url=data.url,
            auth_url=data.auth_url,
            inputs=_inputs(data),
            validate_certs=data.validate_certs,
            input_sources=data.input_sources,
        )
    return {"message": "Credential updated successfully"}


@router.delete(
    "/bulk",
    response_model=BulkDeleteResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete multiple credentials by name",
)
def bulk_delete_credentials(
    body: BulkDeleteRequest,
    ctx: NamespaceAuth,
) -> BulkDeleteResponse:
    """Delete multiple credentials in one request.

    Returns a list of deleted credential names and a map of any errors encountered.
    """
    deleted: list[str] = []
    errors: dict[str, str] = {}
    for db in get_db_session(ctx.namespace):
        deleted, errors = credential_service.delete_credentials(db, body.names)
    return BulkDeleteResponse(deleted=deleted, errors=errors)


@router.delete("/{name}", response_model=MessageResponse)
def delete_credential(
    name: str,
    ctx: NamespaceAuth,
):
    """Delete a credential."""
    for db in get_db_session(ctx.namespace):
        credential_service.delete_credential(db, name)
    return {"message": "Credential deleted"}


@router.post("/{name}/test", response_model=DataResponse[list[InputSourceCheck]])
def test_input_sources(name: str, ctx: NamespaceAuth):
    """Read each field the credential takes from a secret store, as a run would.

    Says which worked and why the others did not; never returns a value.
    """
    from shared.crypto.fernet import cipher_for_session
    from tenant.services.credential_secrets import SecretLookupError, lookup

    for db in get_db_session(ctx.namespace):
        credential = credential_service.get_credential_or_404(db, name)
        cipher = cipher_for_session(db)

        def decrypt(value: str, cipher=cipher) -> str:
            return cipher.decrypt(value.encode()).decode()

        checks = []
        for source in credential.input_sources:
            try:
                lookup(source, decrypt, credential.name)
                checks.append({"field": source.field, "ok": True, "error": ""})
            except SecretLookupError as e:
                checks.append({"field": source.field, "ok": False, "error": str(e)})
        return {"data": checks}
