"""Inventory form (request) and response schemas."""

from pydantic import BaseModel, Field

from shared.web.schemas import EntityOut


class InventoryForm(BaseModel):
    """Posted as ``application/x-www-form-urlencoded`` on create and update."""

    description: str = Field("", max_length=1024)
    environment: str = Field("", max_length=4096)
    # Text column; a sanity bound, not a storage limit.
    groups: str = Field("", max_length=65536)
    known_hosts: str = Field("", max_length=65536)


class InventoryCreateForm(InventoryForm):
    name: str = Field(..., min_length=1, max_length=64)
    # Repeated ``hosts`` fields; unknown names are skipped.
    hosts: list[str] = []


class InventoryUpdateForm(InventoryForm):
    name: str | None = Field(None, max_length=64)
    # Comma-separated; empty keeps the current hosts.
    hosts: str = Field("", max_length=65536)


class InventorySummary(EntityOut):
    """Inventory row as returned by the list endpoint."""

    hosts: list[str] = []


class InventoryOut(InventorySummary):
    """Inventory as returned by the detail endpoint."""

    description: str = ""
    environment: str = ""
    groups: str = ""
    known_hosts: str = ""
    plays: list[str] = []
