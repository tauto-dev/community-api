"""Pydantic schemas for the MCP consent page."""

from pydantic import BaseModel, Field

from shared.web.schemas import ResponseModel


class McpConsentRequestOut(ResponseModel):
    """What the consent page needs about a pending MCP client login."""

    client_name: str
    redirect_host: str


class McpConsentDecision(BaseModel):
    """The user's answer: deny, or approve one namespace with permissions.

    Permissions are validated like an API token's: capped by the user's role
    in that namespace (root/services/api_token_issue.py).
    """

    approve: bool
    namespace_id: int | None = None
    permissions: dict[str, list[str]] = Field(default_factory=dict)


class McpConsentRedirect(ResponseModel):
    """Where the browser goes next: back to the MCP client."""

    redirect_url: str
