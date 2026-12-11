"""
NotificationTarget Model

Where to tell people a run finished: a signed webhook, a Slack incoming
webhook, or email. Applies to every play, or only to the plays linked to it.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Table, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from tenant.models.base import Base

if TYPE_CHECKING:
    from tenant.models.Play import Play

notification_target_plays = Table(
    "notification_target_plays",
    Base.metadata,
    Column(
        "target_id",
        Integer,
        ForeignKey("notification_targets.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("play_id", Integer, ForeignKey("plays.id", ondelete="CASCADE"), primary_key=True),
)


class NotificationTarget(Base):
    __tablename__ = "notification_targets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default="")
    # "webhook" | "slack" | "email"
    type: Mapped[str] = mapped_column(String(16), nullable=False, default="webhook")
    # Fernet-encrypted: webhook/Slack URLs are secrets (anyone holding one can post)
    url: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Fernet-encrypted HMAC key signing webhook bodies ("" = unsigned)
    secret: Mapped[str] = mapped_column(String(512), default="", server_default="")
    # Comma-separated recipients (email targets)
    emails: Mapped[str] = mapped_column(String(1024), default="", server_default="")
    # Comma-separated run outcomes to send: succeeded, failed, cancelled
    events: Mapped[str] = mapped_column(String(64), default="failed", server_default="failed")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # Last delivery: "sent" | "failed" (None = never tried), and why it failed
    last_status: Mapped[str | None] = mapped_column(String(16), default=None)
    last_error: Mapped[str] = mapped_column(String(512), default="", server_default="")
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    createdBy: Mapped[str] = mapped_column(String(64), default="")
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    updatedBy: Mapped[str] = mapped_column(String(64), default="")
    updatedAt: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), init=False
    )
    # Empty = every play in the namespace
    plays: Mapped[list[Play]] = relationship(
        "Play", secondary=notification_target_plays, lazy="selectin", default_factory=list
    )
