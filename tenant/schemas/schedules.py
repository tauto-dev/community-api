"""Play schedule request/response schemas."""

import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from shared.web.schemas import ResponseModel
from tenant.services.run_overrides import RunOverrides


class ScheduleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=64)
    cron: str = Field(..., max_length=128, description="Five-field cron, e.g. '0 3 * * *'")
    timezone: str = Field("UTC", max_length=64, description="IANA name, e.g. 'Europe/Paris'")
    enabled: bool = True
    overrides: RunOverrides | None = None


class ScheduleUpdate(ScheduleIn):
    name: str | None = Field(None, min_length=1, max_length=64)  # type: ignore[assignment]


class ScheduleOut(ResponseModel):
    model_config = ConfigDict(
        from_attributes=True, json_schema_serialization_defaults_required=True
    )

    name: str
    cron: str
    timezone: str
    enabled: bool
    overrides: dict[str, Any] | None = None
    next_run_at: datetime | None = None
    last_run_at: datetime | None = None
    last_run_name: str = ""
    last_error: str = ""
    createdBy: str = ""
    createdAt: datetime | None = None
    updatedBy: str = ""
    updatedAt: datetime | None = None

    @field_validator("overrides", mode="before")
    @classmethod
    def _decode(cls, value: Any) -> Any:
        from tenant.services.survey import masked_overrides

        if isinstance(value, str):
            value = json.loads(value) if value else None
        return masked_overrides(value)
