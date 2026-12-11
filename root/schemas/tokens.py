"""
Pydantic schemas for API token operations.
"""

from pydantic import ConfigDict

from shared.web.schemas import PageMeta, ResponseModel

# GranularPermissions type: maps resource names to list of actions
GranularPermissions = dict[str, list[str]]


class APITokenResponse(ResponseModel):
    """API token response (without the actual token value for list/get)."""

    id: int
    name: str
    description: str | None
    namespace_id: int
    namespace_name: str | None
    permissions: GranularPermissions
    token_last_chars: str
    # Created by an MCP client login (root/services/mcp_oauth_provider.py)
    is_mcp: bool = False
    is_active: bool
    last_used_at: str | None
    expires_at: str | None
    createdAt: str

    model_config = ConfigDict(from_attributes=True)


class APITokenCreateResponse(ResponseModel):
    """Response when creating a token - includes the actual token value."""

    id: int
    name: str
    description: str | None
    namespace_id: int
    namespace_name: str | None
    permissions: GranularPermissions
    token: str  # Only shown once at creation
    token_last_chars: str
    is_active: bool
    expires_at: str | None
    createdAt: str

    model_config = ConfigDict(from_attributes=True)


class APITokenListResponse(ResponseModel):
    """List of API tokens response."""

    data: list[APITokenResponse]
    meta: PageMeta


class APITokenDetailResponse(ResponseModel):
    """Single API token detail response."""

    data: APITokenResponse


class TokenPermissionsResponse(ResponseModel):
    """Resource actions the caller may delegate to a token in one namespace."""

    permissions: GranularPermissions


class NamespaceRef(ResponseModel):
    id: int
    name: str


class TokenNamespacesResponse(ResponseModel):
    """Namespaces a token can be scoped to (the caller's own)."""

    namespaces: list[NamespaceRef]
