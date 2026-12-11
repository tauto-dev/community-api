"""Request and response schemas for the invitations routes."""

from pydantic import ConfigDict

from shared.web.schemas import ResponseModel


# Pydantic models
class InvitationCreatedResponse(ResponseModel):
    """Invitation created response."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=False)

    message: str
    token: str
    expires_at: str
    invite_url: str | None = None


class InvitationAcceptedResponse(ResponseModel):
    """Invitation accepted response."""

    message: str
    namespace: str


class PendingInvitation(ResponseModel):
    """An invitation addressed to the caller. ``token`` is what accepting it takes."""

    id: int
    token: str
    invited_name: str
    namespace_name: str
    expires_at: str
    roles: list[str] = []
    used: bool


class PendingInvitationsResponse(ResponseModel):
    """Pending invitations response."""

    data: list[PendingInvitation]


class InvitationListItem(ResponseModel):
    """An invitation as listed for a namespace's admins (no token)."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=False)

    id: int
    invited_name: str
    roles: list[str]
    expires_at: str
    used: bool
    createdAt: str
    invite_url: str | None = None


class InvitationPreview(ResponseModel):
    """What the community invite page shows before sign-up."""

    invited_name: str
    expires_at: str
