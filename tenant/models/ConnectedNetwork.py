"""
ConnectedNetwork Model

Stores VPN connection configuration for a tenant namespace.
Each connected network can be attached to a Play so that Ansible jobs
connect through an ephemeral VPN sidecar before reaching private hosts.

Supported VPN types: Tailscale, WireGuard, OpenVPN.

The config JSON is Fernet-encrypted at rest — never returned in plaintext
from the API. The shape of the JSON differs by VPN type.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, Enum, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from shared.models.namespace_secrets import NamespaceSecrets
from tenant.models.base import Base


class ConnectedNetworkType(StrEnum):
    TAILSCALE = "tailscale"
    WIREGUARD = "wireguard"
    OPENVPN = "openvpn"


class ConnectedNetwork(NamespaceSecrets, Base):
    """VPN configuration attached to plays for private-network host access."""

    __tablename__ = "connected_networks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default="")
    description: Mapped[str] = mapped_column(String(1024), default="", server_default="")
    type: Mapped[ConnectedNetworkType] = mapped_column(
        Enum(ConnectedNetworkType, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=ConnectedNetworkType.TAILSCALE,
    )
    _config: Mapped[str | None] = mapped_column(
        "config",
        Text,
        nullable=True,
        default=None,
    )

    createdBy: Mapped[str] = mapped_column(String(64), default="", server_default="")
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    updatedBy: Mapped[str] = mapped_column(String(64), default="", server_default="")
    updatedAt: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), init=False
    )

    @property
    def config(self) -> str:
        """Return decrypted config JSON."""
        return self._read_secret("_config")

    @config.setter
    def config(self, value: str) -> None:
        """Encrypt and store config JSON."""
        self._write_secret("_config", value)
