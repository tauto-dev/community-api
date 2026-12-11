"""Request and response schemas for the users routes."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from shared.web.schemas import ResponseModel

MAX_TABLE_COLUMNS = 40
MAX_COLUMN_NAME_LENGTH = 64


# Pydantic models for request/response validation
class UserResponse(ResponseModel):
    """User data response."""

    id: int
    name: str
    email: str
    namespaces: list[str]
    has_local_password: bool = True
    ui_preferences: dict = Field(default_factory=dict)

    model_config = ConfigDict(from_attributes=True)


class UserDetailResponse(ResponseModel):
    """Single user detail response."""

    data: UserResponse


class TableColumnsRequest(BaseModel):
    """Columns a user wants displayed for one resource table."""

    columns: list[str] = Field(..., min_length=1, max_length=MAX_TABLE_COLUMNS)

    @field_validator("columns")
    @classmethod
    def _reject_blank_or_oversized(cls, value: list[str]) -> list[str]:
        for column in value:
            if not column.strip():
                raise ValueError("Column names must not be blank")
            if len(column) > MAX_COLUMN_NAME_LENGTH:
                raise ValueError(
                    f"Column names must be at most {MAX_COLUMN_NAME_LENGTH} characters"
                )
        return value


# Colour triplets (base / content / signal) the customer app offers (front:
# packages/ui colors.config.ts → triplets). Stored as ui_preferences["accentTheme"];
# older values (blue, indigo...) are ignored by the front, which falls back to the default.
AccentTheme = Literal["lime", "glacier", "ultraviolet", "rose", "ocean"]


class AccentRequest(BaseModel):
    """The accent colour theme a user picked on their account page."""

    accent: AccentTheme


# Starting view for resource modals (front: ResourceView). Stored as
# ui_preferences["resourceView"].
ResourceView = Literal["form", "visual"]


class ResourceViewRequest(BaseModel):
    """The view a user wants resources to open in, picked on their account page."""

    view: ResourceView


# Outcomes of the user's own runs to be emailed about. Stored as
# ui_preferences["notifyMyRuns"]; read by tenant.services.run_launcher_notify.
RunOutcome = Literal["failed", "succeeded", "cancelled"]


class RunNotificationRequest(BaseModel):
    """Which outcomes of runs the user started they want an email for (empty: none)."""

    run_outcomes: list[RunOutcome] = Field(default_factory=list, max_length=3)
