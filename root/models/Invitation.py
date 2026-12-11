"""
Invitation model for root database.
Invitation to join a namespace - stored in root DB.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from shared.models.bases import RootBase as Base

if TYPE_CHECKING:
    from shared.models.Namespace import Namespace


class Invitation(Base):
    """
    Invitation to join a namespace. Stored in root DB.
    Uses namespace_name (not FK) to reference tenant.
    """

    __tablename__ = "invitations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    token: Mapped[str] = mapped_column(String(256), unique=True, nullable=False)
    invited_name: Mapped[str] = mapped_column(String(64), nullable=False)
    namespace_name: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("namespaces.name", ondelete="CASCADE"),
        nullable=False,
    )
    namespace: Mapped[Namespace] = relationship(
        "Namespace", backref="invitations", lazy="selectin", init=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    roles: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default_factory=list
    )
    used: Mapped[bool] = mapped_column(Boolean, default=False)
    used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    # Who sent it: accept re-checks the roles against the inviter's current
    # rights. NULL when the inviter's account was deleted, or for invitations sent
    # before this column existed (createdAt tells them apart); accept refuses both.
    invited_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, default=None
    )
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
