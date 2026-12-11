"""
NamespaceUser Model

Links users (by name) to roles within a tenant namespace.
Note: No FK to root.users - uses logical link via user_name.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Boolean, Column, ForeignKey, Integer, String, Table
from sqlalchemy.orm import Mapped, mapped_column, relationship

from shared.models.bases import TenantBase

if TYPE_CHECKING:
    from shared.models.Role import Role

namespace_users_roles = Table(
    "namespace_users_roles",
    TenantBase.metadata,
    Column(
        "namespace_user_id",
        Integer,
        ForeignKey("namespace_users.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("role_id", Integer, ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
)


class NamespaceUser(TenantBase):
    __tablename__ = "namespace_users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    name: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=False, default=None)
    # Who this member is. Access checks match on this, never on ``name``: a
    # username can change hands, an account id never does. Null only on rows
    # whose account was gone when the column was backfilled: they match no one.
    user_id: Mapped[int | None] = mapped_column(
        Integer, unique=True, nullable=True, default=None, comment="root users.id"
    )
    roles: Mapped[list[Role]] = relationship(
        "Role",
        secondary="namespace_users_roles",
        backref="namespace_users",
        default_factory=list,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        nullable=False,
        comment="False when soft-disabled (e.g. by SCIM deprovisioning); reversible",
    )
