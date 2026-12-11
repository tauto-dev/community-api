"""Inventory source request and response schemas."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from tenant.models.InventorySource import InventoryPlugin


class InventorySourceIn(BaseModel):
    """Create or replace an inventory's source (JSON body)."""

    model_config = ConfigDict(extra="forbid")

    plugin: InventoryPlugin
    config: str = Field("", max_length=65536, description="YAML plugin options")
    credential: str = Field(..., min_length=1, max_length=64, description="Cloud credential name")
    host_credential: str | None = Field(None, max_length=64, description="SSH credential name")
    connected_network: str | None = Field(None, max_length=64)
    cron: str = Field("", max_length=128, description='"" = sync by hand only')
    timezone: str = Field("UTC", max_length=64)
    enabled: bool = True


class InventorySourceOut(BaseModel):
    plugin: InventoryPlugin
    config: str
    credential: str | None
    host_credential: str | None
    connected_network: str | None
    cron: str
    timezone: str
    enabled: bool
    next_sync_at: datetime | None
    synced_at: datetime | None
    host_count: int
    last_sync_run_name: str
    last_error: str


class SyncedHostOut(BaseModel):
    name: str
    groups: list[str]
    vars: dict[str, Any]


class SyncStarted(BaseModel):
    message: str
    run_name: str
