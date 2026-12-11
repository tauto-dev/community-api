"""
Inbound webhooks: a GitHub, GitLab, Bitbucket or generic push that starts a play or a workflow.

The public URL is ``/hooks/v1/{namespace}/{hook_id}``: ``hook_id`` is random,
so URLs can't be guessed or listed. Every delivery must be signed with the
webhook's secret (tenant/services/inbound_webhooks.py). ``WebhookDelivery``
remembers delivery ids for a week so a replayed delivery starts nothing.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from tenant.models.base import Base


class InboundWebhook(Base):
    __tablename__ = "inbound_webhooks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    hook_id: Mapped[str] = mapped_column(String(64), unique=True)
    provider: Mapped[str] = mapped_column(String(16))  # github | gitlab | bitbucket | generic
    # Fernet token of the shared secret (namespace data key); shown once.
    secret: Mapped[str] = mapped_column(String(512))
    # Exactly one target.
    play_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("plays.id", ondelete="CASCADE"), index=True, default=None
    )
    workflow_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("workflows.id", ondelete="CASCADE"), index=True, default=None
    )
    # fnmatch pattern on the pushed branch ("main", "release/*", "*").
    branch: Mapped[str] = mapped_column(String(255), default="*", server_default="*")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    last_delivery_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_status: Mapped[str] = mapped_column(String(32), default="", server_default="")
    last_error: Mapped[str] = mapped_column(String(512), default="", server_default="")
    createdBy: Mapped[str] = mapped_column(String(64), default="")
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    updatedBy: Mapped[str] = mapped_column(String(64), default="")
    updatedAt: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), init=False
    )


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (UniqueConstraint("webhook_id", "delivery_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    webhook_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("inbound_webhooks.id", ondelete="CASCADE"), index=True
    )
    delivery_id: Mapped[str] = mapped_column(String(128))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False, index=True
    )
