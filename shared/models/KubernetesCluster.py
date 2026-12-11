"""
TenantKubernetesCluster Model

Stores the tenant's external runners: named Kubernetes clusters that
namespace admins register through the Workspace UI. A namespace can have
several; each run picks one (see tenant.services.kubernetes_config).

When no runner is configured or enabled, the tenant falls back to the
base app cluster.

Sensitive fields (service_account_token) are Fernet-encrypted at rest,
using the same encryption strategy as SSOConnection secrets.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text, true
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from shared.models.bases import TenantBase
from shared.models.namespace_secrets import NamespaceSecrets


class TenantKubernetesCluster(NamespaceSecrets, TenantBase):
    """
    A named external runner (Kubernetes cluster) of the tenant.

    The service_account_token is Fernet-encrypted at rest.
    """

    __tablename__ = "kubernetes_clusters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)

    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default="")

    host: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
        comment="Kubernetes API server URL (e.g. https://api-server:6443)",
        default="",
    )

    ca_cert: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        comment="Base64-encoded CA certificate for the cluster",
        default="",
    )

    _service_account_token: Mapped[str | None] = mapped_column(
        "service_account_token",
        Text,
        nullable=True,
        comment="Fernet-encrypted service account bearer token",
        default=None,
        init=False,
    )

    verify_ssl: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        nullable=False,
        comment="Whether to verify SSL when connecting to the cluster",
    )

    enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default=true(),
        nullable=False,
        comment="When False, jobs fall back to the Tauto app cluster",
    )

    max_concurrent_runs: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        default=None,
        comment="Most non-terminal runs scheduled here at once; NULL = unlimited",
    )

    # ── Audit ────────────────────────────────────────────────────
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), init=False
    )

    # ── InitVar for encrypted field ──────────────────────────────
    def __post_init__(self):
        pass

    # ── Encrypted property: service_account_token ────────────────

    @property
    def service_account_token(self) -> str:
        """Decrypt and return the service account bearer token."""
        return self._read_secret("_service_account_token")

    @service_account_token.setter
    def service_account_token(self, value: str):
        """Encrypt and store the service account bearer token."""
        self._write_secret("_service_account_token", value)

    # ── Helpers ──────────────────────────────────────────────────

    @property
    def has_token(self) -> bool:
        """Return True if a service account token is configured."""
        return bool(self._service_account_token)
