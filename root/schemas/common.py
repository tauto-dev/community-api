"""
Common Pydantic schemas used across routes.
"""

from pydantic import ConfigDict

from shared.web.schemas import ResponseModel


class MessageResponse(ResponseModel):
    """Generic message response."""

    message: str


class PasswordChangeResponse(MessageResponse):
    """Community applies the change at once and says so; cloud omits the flag."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=False)

    verification_required: bool | None = None


class LogoutResponse(MessageResponse):
    """Logout response — optionally includes an IdP logout URL for OIDC SLO."""

    idp_logout_url: str | None = None


class OAuthProvider(ResponseModel):
    id: str
    name: str
    provider_type: str


class OAuthProvidersResponse(ResponseModel):
    """Social login providers configured on this deployment."""

    providers: list[OAuthProvider]
