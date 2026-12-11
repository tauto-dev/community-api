"""Resource version-history response schemas."""

from typing import Any

from shared.web.schemas import PageMeta, ResponseModel


class VersionOut(ResponseModel):
    """One recorded revision of a resource.

    ``snapshot`` is the resource as it was saved (arbitrary per resource type);
    the list endpoint only includes it when ``include_snapshot=true``.
    """

    id: int
    revision: int
    action: str
    changed_by: str
    changed_at: str | None = None
    snapshot: dict[str, Any] | None = None


class VersionListMeta(PageMeta):
    resource_name: str
    resource_type: str
    current_revision: int | None = None
    can_restore: bool


class VersionListResponse(ResponseModel):
    data: list[VersionOut]
    meta: VersionListMeta


class RestoreData(ResponseModel):
    revision: int
    restored_from: int


class RestoreResponse(ResponseModel):
    message: str
    data: RestoreData
