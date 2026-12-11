"""Project form (request) and response schemas."""

from pydantic import BaseModel, Field

from shared.web.schemas import EntityOut


class ProjectForm(BaseModel):
    """Posted as ``application/x-www-form-urlencoded`` on create and update."""

    description: str = Field("", max_length=1024)
    url: str = Field(..., min_length=1, max_length=128)
    branch: str = Field(..., min_length=1, max_length=128)
    path: str = Field(..., min_length=1, max_length=128)
    credential: str | None = Field(None, max_length=64)
    # Galaxy / Automation Hub server for requirements.yml; on update, "" clears it
    # and leaving it out keeps it.
    galaxy_credential: str | None = Field(None, max_length=64)


class ProjectCreateForm(ProjectForm):
    name: str = Field(..., min_length=1, max_length=64)


class ProjectUpdateForm(ProjectForm):
    name: str | None = Field(None, max_length=64)


class ProjectSummary(EntityOut):
    """Project row as returned by the list endpoint."""

    url: str = ""
    branch: str = ""
    path: str = ""
    status: str = ""
    credential: str | None = None
    galaxy_credential: str | None = None


class ProjectOut(ProjectSummary):
    """Project as returned by the detail endpoint."""

    description: str = ""
    plays: list[str] = []
