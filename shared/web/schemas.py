"""
Shared Pydantic v2 request/response schemas used across tenant API routers.
"""

from typing import Annotated, Any, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ResponseModel(BaseModel):
    """Base for every response model.

    Responses always carry every field, so the published schema marks
    defaulted fields as required (generated TS types are then non-optional).

    Built from database rows, many tenant columns are nullable in the live schema even where the ORM model
    sets a default, so old rows can hold NULL. A NULL in a field that is not
    declared ``| None`` falls back to the field's default instead of failing
    response validation (a 500). Fields without a default stay strict.
    """

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    @model_validator(mode="before")
    @classmethod
    def _null_to_default(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        fields = cls.model_fields
        return {
            key: value
            for key, value in data.items()
            if value is not None
            or key not in fields
            or fields[key].is_required()
            or type(None) in get_args(fields[key].annotation)
        }


class MessageResponse(ResponseModel):
    """Generic message response."""

    message: str


class NamedMessageResponse(MessageResponse):
    """Message plus the name of the created entity."""

    name: str


class EntityOut(ResponseModel):
    """Common columns of named, audited entities.

    Timestamps are ``str``: ``shared.database.serializer.serialize`` already
    renders them with ``isoformat()``, and keeping them as strings avoids
    re-formatting (``+00:00`` vs ``Z``) on the wire.
    """

    id: int
    name: str
    createdBy: str = ""
    createdAt: str
    updatedBy: str = ""
    updatedAt: str | None = None


class PageMeta(ResponseModel):
    """Pagination metadata for list endpoints."""

    total_count: int
    page: int
    page_size: int


class DataResponse[T](ResponseModel):
    """Single-item envelope: ``{"data": ...}``."""

    data: T


class PaginatedResponse[T](ResponseModel):
    """List envelope: ``{"data": [...], "meta": {...}}``."""

    data: list[T]
    meta: PageMeta


class BulkDeleteRequest(BaseModel):
    """Request body for bulk-delete endpoints."""

    names: Annotated[
        list[str],
        Field(
            min_length=1,
            max_length=100,
            description="List of entity names to delete (1–100 items).",
        ),
    ]


class BulkDeleteResponse(ResponseModel):
    """Response body for bulk-delete endpoints."""

    deleted: list[str] = Field(
        default_factory=list,
        description="Names of entities that were successfully deleted.",
    )
    errors: dict[str, str] = Field(
        default_factory=dict,
        description="Map of entity name → error message for any that failed.",
    )


class CsrfTokenResponse(ResponseModel):
    """Token to send back in ``X-CSRFToken`` on mutating requests."""

    csrf_token: str
