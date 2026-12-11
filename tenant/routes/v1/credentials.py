"""
Credentials routes for tenant API.
FastAPI implementation.
Supports two credential types: 'server' (SSH) and 'git' (repository access).
"""

from typing import cast

from fastapi import APIRouter, HTTPException, Query, Request, status
from sqlalchemy import or_

from shared.database.serializer import serialize
from shared.database.session import get_db_session
from shared.database.sorting import apply_sort
from shared.observability.logging import get_logger
from shared.web.schemas import (
    DataResponse,
    PaginatedResponse,
)
from tenant.models.Credential import Credential, CredentialType
from tenant.schemas.credentials import (
    CREDENTIAL_PUBLIC_FIELDS,
    MASKED_VALUE,
    SECRET_FIELDS,
    CredentialOut,
    CredentialSummary,
)
from tenant.services.credential_service import input_sources_out
from tenant.utils.auth_context import NamespaceAuth

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/credentials", tags=["credentials"])


@router.get("", response_model=PaginatedResponse[CredentialSummary])
def get_all_credentials(
    request: Request,
    ctx: NamespaceAuth,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: str | None = Query(None),
    credential_type: str | None = Query(None, alias="type"),
    sort_by: str = Query("createdAt"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
):
    """Get all credentials with pagination and filtering."""
    for db in get_db_session(ctx.namespace):
        query = db.query(Credential)

        if search:
            query = query.filter(
                or_(
                    Credential.name.ilike(f"%{search}%"),
                    Credential.description.ilike(f"%{search}%"),
                    Credential.username.ilike(f"%{search}%"),
                )
            )

        # Filter by credential type
        if credential_type:
            try:
                cred_type = CredentialType(credential_type)
                query = query.filter(Credential.type == cred_type)
            except ValueError:
                pass  # Ignore invalid type filter

        total_count = query.count()

        if total_count == 0:
            return {
                "data": [],
                "meta": {"total_count": 0, "page": page, "page_size": page_size},
            }

        query = apply_sort(
            query, Credential, sort_by, order, allowed=CredentialSummary.model_fields
        )

        credentials = query.limit(page_size).offset((page - 1) * page_size).all()

        serialized_credentials = serialize(credentials, include=CredentialSummary.model_fields)
        for row, credential in zip(serialized_credentials or [], credentials, strict=True):
            row["input_sources"] = input_sources_out(credential)  # type: ignore[index]

        return {
            "data": serialized_credentials,
            "meta": {
                "total_count": total_count,
                "page": page,
                "page_size": page_size,
            },
        }


@router.get("/{name}", response_model=DataResponse[CredentialOut])
def get_credential(
    name: str,
    ctx: NamespaceAuth,
):
    """Get a specific credential."""
    for db in get_db_session(ctx.namespace):
        credential = db.query(Credential).filter_by(name=name).first()
        if not credential:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Credential not found"
            )

        # Secrets are never serialized; report only whether each one is set.
        data = cast(dict, serialize(credential, include=CREDENTIAL_PUBLIC_FIELDS))
        data |= {f: MASKED_VALUE if getattr(credential, f) else "" for f in SECRET_FIELDS}
        data["input_sources"] = input_sources_out(credential)

        return {"data": data}
