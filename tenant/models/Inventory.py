"""
Inventory Model

Groups hosts together for Ansible playbook execution within a tenant.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Table, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from tenant.models.base import Base

if TYPE_CHECKING:
    from tenant.models.Host import Host
    from tenant.models.InventorySource import InventorySource

inventory_hosts = Table(
    "inventory_hosts",
    Base.metadata,
    Column(
        "inventory_id", Integer, ForeignKey("inventories.id", ondelete="CASCADE"), primary_key=True
    ),
    Column("host_id", Integer, ForeignKey("hosts.id", ondelete="CASCADE"), primary_key=True),
)


class Inventory(Base):
    """Ansible inventory grouping hosts."""

    __tablename__ = "inventories"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default="")
    description: Mapped[str] = mapped_column(String(1024), default="")
    environment: Mapped[str] = mapped_column(String(4096), default="", server_default="")
    # Ansible groups as YAML, see tenant.services.inventory_groups.
    groups: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Pinned SSH host keys (known_hosts format); set = strict host key checking
    # for this inventory's runs. See tenant.services.known_hosts.
    known_hosts: Mapped[str] = mapped_column(Text, default="", server_default="")
    hosts: Mapped[list[Host]] = relationship(
        "Host", secondary=inventory_hosts, backref="inventories", default_factory=list
    )
    # Cloud inventory plugin whose synced hosts join the static ones (optional).
    source: Mapped[InventorySource | None] = relationship(
        "InventorySource",
        back_populates="inventory",
        uselist=False,
        cascade="all, delete-orphan",
        lazy="selectin",
        default=None,
    )
    createdBy: Mapped[str] = mapped_column(String(64), default="")
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    updatedBy: Mapped[str] = mapped_column(String(64), default="")
    updatedAt: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), init=False
    )
