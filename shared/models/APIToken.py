"""
API Token model for root database.
Allows users to generate long-lived API tokens with specific permissions.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from shared.models.bases import RootBase

if TYPE_CHECKING:
    from shared.models.Namespace import Namespace
    from shared.models.User import User


class APIToken(RootBase):
    __tablename__ = "api_tokens"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    namespace_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("namespaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    token_hash: Mapped[str] = mapped_column(String(256), unique=True, nullable=False, default="")
    token_last_chars: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    description: Mapped[str | None] = mapped_column(String(1024), default="")

    # Permissions - stored as JSON with granular actions
    # Format: {"projects": ["read", "write"], "hosts": ["read", "write", "delete"], ...}
    permissions: Mapped[dict] = mapped_column(JSON, nullable=False, default_factory=dict)

    # Metadata
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    # MCP OAuth grants (root/services/mcp_oauth_provider.py): the token value is
    # the OAuth access token, rotated together with the refresh token on refresh.
    oauth_client_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("oauth_clients.client_id", ondelete="CASCADE"),
        nullable=True,
        default=None,
    )
    refresh_token_hash: Mapped[str | None] = mapped_column(
        String(256), unique=True, nullable=True, default=None
    )

    # Timestamps
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), unique=False, init=False
    )
    updatedAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        unique=False,
        init=False,
    )

    user: Mapped[User] = relationship("User", backref="api_tokens", init=False)
    namespace: Mapped[Namespace] = relationship("Namespace", backref="api_tokens", init=False)

    def get_permissions_dict(self) -> dict[str, list[str]]:
        """Get permissions as a dictionary."""
        return self.permissions if self.permissions else {}

    def get_resource_list(self) -> list[str]:
        """Get list of resources (keys) for display."""
        return list(self.permissions.keys()) if self.permissions else []

    def has_permission(self, resource: str, action: str) -> bool:
        """Check if token has specific permission for resource and action."""
        if not self.permissions:
            return False
        resource_perms = self.permissions.get(resource, [])
        return action in resource_perms

    def set_permissions(self, permissions: dict[str, list[str]]):
        """Set permissions from a dictionary."""
        self.permissions = permissions
