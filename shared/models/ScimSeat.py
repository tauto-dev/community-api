"""ScimSeat Model

A namespace seat pushed by the IdP over SCIM. A seat grants nothing by itself:
it turns into membership only when a Tauto user whose verified email matches
passes this namespace's SSO gate (consent and proof of the address in one
step). SCIM never creates, looks up or changes global Tauto accounts.
"""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from shared.models.bases import TenantBase


class ScimSeat(TenantBase):
    __tablename__ = "scim_seats"
    __table_args__ = (
        UniqueConstraint("connection_id", "email", name="uq_scim_seats_connection_email"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    connection_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("sso_connections.id", ondelete="CASCADE"), nullable=False
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False, comment="lower-cased")
    external_id: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    user_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=None, comment="root users.id once claimed"
    )
    _pending_role_ids: Mapped[str] = mapped_column(
        "pending_role_ids", Text, nullable=False, default="[]"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )

    @property
    def pending_role_ids(self) -> list[int]:
        """Roles granted by SCIM groups before the seat was claimed."""
        return json.loads(self._pending_role_ids or "[]")

    @pending_role_ids.setter
    def pending_role_ids(self, value: list[int]) -> None:
        self._pending_role_ids = json.dumps(sorted(set(value)))
