"""
Audit trail of platform admin actions. Root database only.

One row per mutation made through the admin console or ``admin.cli``,
written in the same transaction as the change it records.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from shared.models.bases import RootBase


class AdminAuditEvent(RootBase):
    __tablename__ = "admin_audit_events"
    __table_args__ = (
        Index("ix_admin_audit_events_created_at_id", "created_at", "id"),
        Index("ix_admin_audit_events_target", "target_type", "target_id"),
        Index("ix_admin_audit_events_actor_user_id", "actor_user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[str] = mapped_column(String(128), nullable=False)
    # Who acted. The user row may later be deleted, so the label (email, or
    # "cli") is kept alongside a nullable FK.
    actor_label: Mapped[str] = mapped_column(String(128), nullable=False)
    actor_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, default=None
    )
    # {"before": {...}, "after": {...}, "reason": "..."} — whatever the action needs.
    details: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=False, default_factory=dict
    )
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, init=False
    )
