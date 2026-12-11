"""Host form (request) and response schemas."""

from datetime import date
from typing import Any

from pydantic import BaseModel, Field, field_validator

from shared.web.schemas import EntityOut, ResponseModel
from tenant.services.os_eol import EolStatus


class HostForm(BaseModel):
    """Posted as ``application/x-www-form-urlencoded`` on create and update."""

    description: str = Field("", max_length=1024)
    hostname: str = Field("", max_length=64)
    ip: str = Field("", max_length=45)
    credential: str | None = Field(None, max_length=64)
    # Not stored (hosts have no port column); validated for API compatibility.
    port: int | None = Field(None, ge=1, le=65535)
    environment: str = Field("", max_length=4096)

    @field_validator("port", mode="before")
    @classmethod
    def _blank_port_is_unset(cls, value):
        """A cleared form field arrives as an empty string: "not set", not invalid."""
        return None if isinstance(value, str) and not value.strip() else value


class HostCreateForm(HostForm):
    name: str = Field(..., min_length=1, max_length=64)
    port: int | None = Field(22, ge=1, le=65535)


class HostUpdateForm(HostForm):
    name: str | None = Field(None, max_length=64)


class HostSummary(EntityOut):
    """Host row as returned by the list endpoint, with its latest OS snapshot."""

    hostname: str = ""
    ip: str = ""
    credential: str | None = None
    os_name: str | None = None
    os_version: str | None = None
    eol_status: EolStatus | None = None
    eol_date: str | None = None


class HostOut(EntityOut):
    """Host as returned by the detail endpoint."""

    description: str = ""
    hostname: str = ""
    ip: str = ""
    environment: str = ""
    credential_id: int | None = None
    credential: str | None = None
    inventories: list[str] = []


class HostFactOut(ResponseModel):
    """Latest gathered system facts for a host."""

    id: int
    host_name: str
    host_id: int | None = None
    facts: dict[str, Any]
    os_name: str | None = None
    os_version: str | None = None
    os_family: str | None = None
    kernel: str | None = None
    arch: str | None = None
    uptime_seconds: int | None = None
    tailscale_ip: str | None = None
    eol_status: EolStatus | None = None
    eol_date: date | None = None
    last_run_id: int | None = None
    last_run_name: str = ""
    gathered_at: str | None = None
    updatedAt: str | None = None


class FactChangeOut(ResponseModel):
    key: str
    before: Any = None
    after: Any = None


class HostFactChangeOut(ResponseModel):
    """One entry of a host's fact history: what a run's gathered facts changed.

    ``changes`` is empty for the first capture.
    """

    id: int
    host_name: str
    changes: list[FactChangeOut] = []
    run_id: int | None = None
    run_name: str = ""
    gathered_at: str | None = None
