"""
Host Model

Represents a managed host/server in the Ansible inventory within a tenant.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from tenant.models.base import Base

if TYPE_CHECKING:
    from tenant.models.Credential import Credential


class Host(Base):
    """Managed host/server in Ansible inventory."""

    __tablename__ = "hosts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, nullable=False, init=False)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default="")
    description: Mapped[str] = mapped_column(String(1024), default="")
    hostname: Mapped[str] = mapped_column(String(64), default="")
    # 45 chars fits the longest IPv6 form (IPv4-mapped, e.g. ::ffff:255.255.255.255).
    ip: Mapped[str] = mapped_column(String(45), default="")
    environment: Mapped[str] = mapped_column(String(4096), default="", server_default="")
    credential_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("credentials.id", ondelete="SET NULL"), default=None
    )
    credential: Mapped[Credential | None] = relationship(
        "Credential", backref="hosts", lazy="selectin", default=None
    )
    createdBy: Mapped[str] = mapped_column(String(64), default="")
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    updatedBy: Mapped[str] = mapped_column(String(64), default="")
    updatedAt: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), init=False
    )
