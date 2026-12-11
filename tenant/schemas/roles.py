"""IAM role response schemas."""

from pydantic import Field

from shared.web.schemas import EntityOut


class RoleSummary(EntityOut):
    """Role row as returned by the list endpoint."""


class RoleOut(RoleSummary):
    """Role as returned by the detail endpoint."""

    description: str = ""
    endpoints: dict[str, str] = Field(
        default_factory=dict,
        description="Resource type → permission letters, e.g. {'projects': 'rwd'}.",
    )
