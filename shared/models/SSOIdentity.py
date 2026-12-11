"""SSOIdentity Model

Binds a Tauto user to their account at a namespace's IdP, by the IdP's
``(issuer, sub)`` — never by email. The tenant IdP is run by the namespace
admin and can put any value in the ``email`` claim; only the ``sub`` it
returned the first time this user passed the gate identifies them later.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from shared.models.bases import TenantBase


class SSOIdentity(TenantBase):
    __tablename__ = "sso_identities"
    __table_args__ = (
        UniqueConstraint("connection_id", "sub", name="uq_sso_identities_connection_sub"),
        UniqueConstraint("connection_id", "user_id", name="uq_sso_identities_connection_user"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    connection_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("sso_connections.id", ondelete="CASCADE"), nullable=False
    )
    issuer: Mapped[str] = mapped_column(String(512), nullable=False)
    sub: Mapped[str] = mapped_column(String(255), nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, comment="root users.id")
    linked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
