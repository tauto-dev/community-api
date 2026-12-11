"""
Resource Version Models

Stores immutable full-snapshot version history for namespace-scoped resources:
credentials, hosts, inventories, plays, and projects.

Each mutation (create, update, restore) appends a new revision row with a
complete JSON snapshot of the resource state at that point in time.
Versions are cascade-deleted when the parent resource is deleted. A revision
number is unique per resource (record_version serializes writers on the
resource row; the constraint is the backstop).
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from tenant.models import Base


class CredentialVersion(Base):
    """Immutable version snapshot for a credential."""

    __tablename__ = "credential_versions"
    __table_args__ = (
        UniqueConstraint("credential_id", "revision", name="uq_credential_versions_revision"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    credential_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("credentials.id", ondelete="CASCADE"),
        nullable=False,
        default=0,
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    action: Mapped[str] = mapped_column(String(16), nullable=False, default="create")
    snapshot: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    changed_by: Mapped[str] = mapped_column(String(64), default="")
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        default_factory=lambda: datetime.now(UTC),
        init=False,
    )


class HostVersion(Base):
    """Immutable version snapshot for a host."""

    __tablename__ = "host_versions"
    __table_args__ = (UniqueConstraint("host_id", "revision", name="uq_host_versions_revision"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    host_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("hosts.id", ondelete="CASCADE"),
        nullable=False,
        default=0,
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    action: Mapped[str] = mapped_column(String(16), nullable=False, default="create")
    snapshot: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    changed_by: Mapped[str] = mapped_column(String(64), default="")
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        default_factory=lambda: datetime.now(UTC),
        init=False,
    )


class InventoryVersion(Base):
    """Immutable version snapshot for an inventory."""

    __tablename__ = "inventory_versions"
    __table_args__ = (
        UniqueConstraint("inventory_id", "revision", name="uq_inventory_versions_revision"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    inventory_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("inventories.id", ondelete="CASCADE"),
        nullable=False,
        default=0,
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    action: Mapped[str] = mapped_column(String(16), nullable=False, default="create")
    snapshot: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    changed_by: Mapped[str] = mapped_column(String(64), default="")
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        default_factory=lambda: datetime.now(UTC),
        init=False,
    )


class PlayVersion(Base):
    """Immutable version snapshot for a play."""

    __tablename__ = "play_versions"
    __table_args__ = (UniqueConstraint("play_id", "revision", name="uq_play_versions_revision"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    play_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("plays.id", ondelete="CASCADE"),
        nullable=False,
        default=0,
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    action: Mapped[str] = mapped_column(String(16), nullable=False, default="create")
    snapshot: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    changed_by: Mapped[str] = mapped_column(String(64), default="")
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        default_factory=lambda: datetime.now(UTC),
        init=False,
    )


class ProjectVersion(Base):
    """Immutable version snapshot for a project."""

    __tablename__ = "project_versions"
    __table_args__ = (
        UniqueConstraint("project_id", "revision", name="uq_project_versions_revision"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    project_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        default=0,
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    action: Mapped[str] = mapped_column(String(16), nullable=False, default="create")
    snapshot: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    changed_by: Mapped[str] = mapped_column(String(64), default="")
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        default_factory=lambda: datetime.now(UTC),
        init=False,
    )


class RoleVersion(Base):
    """Immutable version snapshot for an IAM role."""

    __tablename__ = "role_versions"
    __table_args__ = (UniqueConstraint("role_id", "revision", name="uq_role_versions_revision"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    role_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("roles.id", ondelete="CASCADE"),
        nullable=False,
        default=0,
        index=True,
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    action: Mapped[str] = mapped_column(String(16), nullable=False, default="create")
    snapshot: Mapped[str] = mapped_column(Text, nullable=False, default="{}", server_default="{}")
    changed_by: Mapped[str] = mapped_column(String(64), default="", server_default="")
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        default_factory=lambda: datetime.now(UTC),
        init=False,
    )


class ConnectedNetworkVersion(Base):
    """Immutable version snapshot for a connected network (VPN config)."""

    __tablename__ = "connected_network_versions"
    __table_args__ = (
        UniqueConstraint(
            "connected_network_id", "revision", name="uq_connected_network_versions_revision"
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    connected_network_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("connected_networks.id", ondelete="CASCADE"),
        nullable=False,
        default=0,
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    action: Mapped[str] = mapped_column(String(16), nullable=False, default="create")
    snapshot: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    changed_by: Mapped[str] = mapped_column(String(64), default="")
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        default_factory=lambda: datetime.now(UTC),
        init=False,
    )
