"""
AuditEvent Model

Who did what in a namespace: one row per create/update/delete of a
configuration resource, per run started, cancelled or stopped. Written in the
same transaction as the change (see ``tenant.services.audit``).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from tenant.models.base import Base


class AuditEvent(Base):
    __tablename__ = "audit_events"
    # The audit page filters by actor or resource type and sorts newest first.
    __table_args__ = (
        Index("ix_audit_events_actor_at", "actor", "at"),
        Index("ix_audit_events_resource_type_at", "resource_type", "at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True, init=False
    )
    # User name, "<user> (API token)", "schedule:<name>", "scim" or "system"
    actor: Mapped[str] = mapped_column(String(128), default="system")
    # create | update | delete | start | cancel | stop | sign_in
    action: Mapped[str] = mapped_column(String(32), default="")
    resource_type: Mapped[str] = mapped_column(String(64), default="")
    resource_name: Mapped[str] = mapped_column(String(255), default="")
    # Changed field names for updates (never values: some are secrets)
    detail: Mapped[str] = mapped_column(String(1024), default="")
    request_id: Mapped[str] = mapped_column(String(64), default="")
