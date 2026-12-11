"""Request and response schemas for the namespace routes."""

from pydantic import BaseModel

from shared.web.schemas import ResponseModel


# Pydantic models
class UserNamespacesResponse(ResponseModel):
    """User's namespace names response."""

    data: list[str]


class NamespaceCreatedResponse(ResponseModel):
    """Namespace created response."""

    message: str
    name: str


class NamespaceDeletionScheduledResponse(ResponseModel):
    """Namespace accepted for deletion; teardown runs asynchronously."""

    message: str
    name: str


class NamespaceRestoreResponse(ResponseModel):
    """Namespace reopened from a closure email."""

    message: str
    name: str
    # True when billing still needs the user's attention — either a Checkout
    # session to complete, or billing was unreachable and never resumed.
    # Where the user has to go is the client's decision — this only says that
    # something is still needed. There is deliberately no URL here: resuming
    # billing never produces one (Checkout is embedded, so Stripe returns a
    # client secret), and the field that used to carry it was navigated to as if
    # it were a path.
    billing_action_required: bool


class NamespaceSettingsResponse(ResponseModel):
    """Namespace security settings and branding."""

    require_2fa: bool
    display_name: str | None = None
    has_logo: bool = False
    # Changes with the image: use it as a cache-busting query parameter.
    logo_version: str | None = None


class NamespaceSettingsUpdate(BaseModel):
    """Namespace security settings update payload."""

    require_2fa: bool | None = None
    # "" (or blank) clears it; omitted leaves it unchanged.
    display_name: str | None = None


class DepartureCheckResponse(ResponseModel):
    """Whether the caller may leave, and what leaving would cost."""

    can_leave: bool
    reason: str | None = None
    member_count: int
    administrator_count: int | None = None
