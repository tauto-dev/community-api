"""
HostFact Model

Latest snapshot of the system facts Ansible gathered for a managed host, keyed
by inventory host name. One row per host, overwritten on every run that gathers
facts. Populated by ``tenant.services.host_facts.persist_host_facts``.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, Date, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from tenant.models.base import Base


class HostFact(Base):
    """Latest gathered-fact snapshot for one managed host."""

    __tablename__ = "host_facts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    # Ansible ``inventory_hostname``. Not an FK: an inventory can name hosts that
    # have no ``hosts`` row. ``host_id`` links to one when it exists.
    host_name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default="")
    host_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("hosts.id", ondelete="SET NULL"), default=None
    )

    # Trimmed raw fact dict (whitelist enforced by the callback plugin).
    facts: Mapped[dict] = mapped_column(JSON, nullable=False, default_factory=dict)

    # Extracted for cheap list display, sorting and the out-of-date badge.
    os_name: Mapped[str | None] = mapped_column(String(64), default=None)
    os_version: Mapped[str | None] = mapped_column(String(32), default=None)
    os_family: Mapped[str | None] = mapped_column(String(32), default=None)
    kernel: Mapped[str | None] = mapped_column(String(128), default=None)
    arch: Mapped[str | None] = mapped_column(String(32), default=None)
    uptime_seconds: Mapped[int | None] = mapped_column(Integer, default=None)
    tailscale_ip: Mapped[str | None] = mapped_column(String(45), default=None)

    # "supported" | "approaching" | "eol" | "unknown" — see tenant.services.os_eol.
    eol_status: Mapped[str | None] = mapped_column(String(16), default=None)
    eol_date: Mapped[date | None] = mapped_column(Date, default=None)

    last_run_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("runs.id", ondelete="SET NULL"), default=None
    )
    last_run_name: Mapped[str] = mapped_column(String(64), default="")

    gathered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    updatedAt: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), init=False
    )
