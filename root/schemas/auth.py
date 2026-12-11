"""
Pydantic schemas for authentication routes.
"""

from pydantic import BaseModel, EmailStr, Field, model_serializer

from shared.web.schemas import ResponseModel


class RegisterRequest(BaseModel):
    """Registration request schema (used for OpenAPI documentation only).

    Actual enforcement is done in the route handler so limits can be read from
    env vars (PASSWORD_MIN_LENGTH / PASSWORD_MAX_LENGTH) at runtime.
    """

    email: EmailStr = Field(..., max_length=128)
    password: str = Field(..., min_length=8, max_length=128)
    name: str = Field(..., min_length=2, max_length=64)


class RegisterResponse(ResponseModel):
    """Account created; a code was emailed to confirm the address before sign-in."""

    message: str
    verification_required: bool


class LoginRequest(BaseModel):
    """Login request schema."""

    email: EmailStr
    password: str


class TokenResponse(ResponseModel):
    """Token response schema."""

    data: str
    username: str
    exp: int


class PartialTokenResponse(ResponseModel):
    """2FA is required: a partial token to finish the challenge or set 2FA up.

    Exactly one of ``requires_2fa`` / ``requires_2fa_setup`` is true.
    """

    username: str
    partial_token: str
    requires_2fa: bool = False
    requires_2fa_setup: bool = False

    @model_serializer(mode="wrap")
    def _only_the_true_step(self, handler):
        # The wire shape predates this model: only the step that applies is sent.
        # Fronts parse each flag as an optional literal ``true``, so a ``false`` breaks them.
        data = handler(self)
        for flag in ("requires_2fa", "requires_2fa_setup"):
            if data.get(flag) is False:
                del data[flag]
        return data


class OAuthLoginResponse(ResponseModel):
    """A social sign-in's result: a JWT, or a 2FA challenge.

    The JWT is ``jwt``, not ``data``: the front's fetcher unwraps a top-level
    ``data`` key, which would drop every other field.
    """

    username: str
    jwt: str | None = None
    exp: int | None = None
    requires_2fa: bool = False
    requires_2fa_setup: bool = False
    partial_token: str | None = None


class TokenRefreshResponse(ResponseModel):
    """Token refresh response schema."""

    data: str
    username: str
    exp: int


class IdentifyResponse(ResponseModel):
    """Available authentication methods for a given email address."""

    exists: bool
    has_password: bool
    has_otp: bool
    has_oauth: bool
