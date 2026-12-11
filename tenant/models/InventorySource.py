"""
InventorySource Model

A cloud inventory plugin attached to an inventory (at most one). A sync runs
``ansible-inventory --list`` in a runner pod and keeps the result as a JSON
snapshot here; runs of plays on that inventory render the snapshot next to its
static hosts. Synced hosts are never imported into the ``hosts`` table.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tenant.models.base import Base

if TYPE_CHECKING:
    from tenant.models.ConnectedNetwork import ConnectedNetwork
    from tenant.models.Credential import Credential
    from tenant.models.Inventory import Inventory


class InventoryPlugin(StrEnum):
    """Supported inventory plugins; the value is also the plugin file's suffix."""

    AWS_EC2 = "aws_ec2"
    AZURE_RM = "azure_rm"
    GCP_COMPUTE = "gcp_compute"
    VMWARE_VM_INVENTORY = "vmware_vm_inventory"


class InventorySource(Base):
    __tablename__ = "inventory_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    inventory_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("inventories.id", ondelete="CASCADE"), unique=True, default=None
    )
    plugin: Mapped[InventoryPlugin] = mapped_column(
        Enum(InventoryPlugin, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=InventoryPlugin.AWS_EC2,
    )
    # YAML plugin options (regions, filters, keyed_groups...). The ``plugin``
    # key is always set server-side from ``plugin``.
    config: Mapped[str] = mapped_column(Text, default="", server_default="")
    credential_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("credentials.id", ondelete="SET NULL"), default=None
    )
    # SSH credential every synced host connects with.
    host_credential_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("credentials.id", ondelete="SET NULL"), default=None
    )
    # A vCenter or private API reachable only through a connected network.
    connected_network_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("connected_networks.id", ondelete="SET NULL"), default=None
    )
    # Scheduled sync ("" = manual only), same semantics as play schedules.
    cron: Mapped[str] = mapped_column(String(128), default="", server_default="")
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", server_default="UTC")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    next_sync_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True, default=None
    )
    # Last good ``ansible-inventory --list`` output (JSON), kept on a failed sync.
    snapshot: Mapped[str] = mapped_column(Text, default="", server_default="", deferred=True)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    host_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_sync_run_name: Mapped[str] = mapped_column(String(128), default="", server_default="")
    last_error: Mapped[str] = mapped_column(String(1024), default="", server_default="")
    createdBy: Mapped[str] = mapped_column(String(64), default="")
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    updatedBy: Mapped[str] = mapped_column(String(64), default="")
    updatedAt: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), init=False
    )

    inventory: Mapped[Inventory | None] = relationship(
        "Inventory", back_populates="source", default=None
    )
    credential: Mapped[Credential | None] = relationship(
        "Credential", foreign_keys=[credential_id], lazy="selectin", default=None
    )
    host_credential: Mapped[Credential | None] = relationship(
        "Credential", foreign_keys=[host_credential_id], lazy="selectin", default=None
    )
    connected_network: Mapped[ConnectedNetwork | None] = relationship(
        "ConnectedNetwork", lazy="selectin", default=None
    )
