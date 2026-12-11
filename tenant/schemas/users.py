"""Namespace user response schemas."""

from pydantic import Field

from shared.web.schemas import ResponseModel


class NamespaceUserSummary(ResponseModel):
    """Namespace member row as returned by the list endpoint."""

    id: int
    user_id: int | None = Field(
        default=None, description="The member's account id (root users.id), e.g. for reset links."
    )
    name: str
    is_active: bool = True
    roles: list[str] = []
    ssoManaged: bool = Field(default=False, description="Provisioned by an external IdP.")


class NamespaceUserOut(ResponseModel):
    """Namespace member as returned by the detail endpoint."""

    id: int
    name: str
    roles: list[str]


class MyRole(ResponseModel):
    name: str
    endpoints: dict[str, str]


class MyProfileOut(ResponseModel):
    """The caller's own membership, with full role permissions."""

    id: int
    name: str
    roles: list[MyRole]
