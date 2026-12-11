"""
SSOConnection Model

Stores per-tenant SSO/OIDC configuration.
Each namespace can have one or more SSO connections configured
by namespace admins through the UI.

Sensitive fields (client_secret) are Fernet-encrypted at rest.
"""

from __future__ import annotations

import json
from dataclasses import InitVar
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from shared.models.bases import TenantBase
from shared.models.namespace_secrets import NamespaceSecrets


class SSOConnection(NamespaceSecrets, TenantBase):
    """
    Per-tenant SSO connection configuration  (Tier 2).

    Each namespace supports exactly **one** SSO connection (Keycloak OIDC).

    Provider type:
      - "oidc" : Keycloak OIDC (the only supported provider)

    Secrets are Fernet-encrypted at rest in the database.
    """

    __tablename__ = "sso_connections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    name: Mapped[str] = mapped_column(
        String(128), nullable=False, unique=True, comment="Human-readable label", default=""
    )
    provider_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="oidc",
        comment="oidc (Keycloak)",
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # ── OIDC / OAuth connection details ──────────────────────────
    issuer_url: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
        comment="OIDC issuer URL (e.g. http://host/realms/myrealm)",
        default="",
    )
    client_id: Mapped[str | None] = mapped_column(String(256), nullable=True, default="")
    _client_secret: Mapped[str | None] = mapped_column(
        "client_secret",
        Text,
        nullable=True,
        comment="Fernet-encrypted OAuth client secret",
        default=None,
        init=False,
    )
    scopes: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
        default="openid email profile",
        comment="Space-separated OIDC scopes",
    )

    # ── Role mapping ─────────────────────────────────────────────
    role_claim: Mapped[str | None] = mapped_column(
        String(256),
        nullable=True,
        comment="Dot-path to roles in ID token (e.g. realm_access.roles)",
        default="",
    )
    _role_map: Mapped[str | None] = mapped_column(
        "role_map",
        Text,
        nullable=True,
        comment='JSON dict: {"oidc_role": "local_role"}',
        default=None,
        init=False,
    )
    role_sync_mode: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="none",
        comment="none | additive | strict",
    )

    # ── Auto-provisioning ────────────────────────────────────────
    auto_provision: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
        comment="Auto-create NamespaceUser on first SSO login",
    )
    enforce_sso: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
        comment="When true, only SSO login is allowed for this namespace",
    )

    # ── SCIM provisioning ─────────────────────────────────────────
    scim_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
        comment="When true, this connection accepts SCIM 2.0 provisioning requests",
    )
    # SHA-256 hash, not encrypted — same one-way scheme as API tokens
    # (shared.security.tokens.hash_token). The plaintext is shown to the
    # admin once at generation time and never stored, so there is nothing
    # to decrypt; a plain nullable column needs none of the InitVar/
    # @property indirection client_secret/role_map require below.
    scim_token: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="SHA-256 hash of the SCIM bearer token",
        default=None,
    )

    # ── Automatic background sync ────────────────────────────────
    auto_sync_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
        comment="Run Sync Users automatically on a fixed interval in the "
        "background, independent of login-time sync and the manual Sync button",
    )
    last_auto_sync_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        comment="When the background auto-sync sweep last ran this connection",
    )

    # ── Provider metadata cache ──────────────────────────────────
    _metadata_cache: Mapped[str | None] = mapped_column(
        "metadata_cache", Text, nullable=True, default=None, init=False
    )
    metadata_cached_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    # ── Audit ────────────────────────────────────────────────────
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), init=False
    )

    client_secret: InitVar[str | None] = None  # type: ignore[misc]
    role_map: InitVar[dict | None] = None  # type: ignore[misc]

    def __post_init__(
        self,
        client_secret: str | None,
        role_map: dict | None,
    ):
        if not self.issuer_url:
            self.issuer_url = ""
        if client_secret:
            self.client_secret = client_secret
        if role_map:
            self.role_map = role_map

    # ── Encrypted property: client_secret ────────────────────────

    @property  # type: ignore[misc]
    def client_secret(self) -> str:
        """Decrypt and return the OAuth client secret."""
        return self._read_secret("_client_secret")

    @client_secret.setter
    def client_secret(self, value: str):
        """Encrypt and store the OAuth client secret."""
        self._write_secret("_client_secret", value)

    # ── JSON property: role_map ──────────────────────────────────

    @property  # type: ignore[misc]
    def role_map(self) -> dict:
        """Parse and return the role mapping dict."""
        if not self._role_map:
            return {}
        try:
            return json.loads(self._role_map)
        except (json.JSONDecodeError, TypeError):
            return {}

    @role_map.setter
    def role_map(self, value: dict | None):
        """Serialize and store the role mapping dict."""
        self._role_map = json.dumps(value) if value else None

    # ── JSON property: metadata_cache ────────────────────────────

    @property
    def metadata_cache(self) -> dict:
        if not self._metadata_cache:
            return {}
        try:
            return json.loads(self._metadata_cache)
        except (json.JSONDecodeError, TypeError):
            return {}

    @metadata_cache.setter
    def metadata_cache(self, value: dict | None):
        self._metadata_cache = json.dumps(value) if value else None

    # ── Helpers ──────────────────────────────────────────────────

    @property
    def is_role_mapping_enabled(self) -> bool:
        """Return True when role mapping is configured."""
        return bool(self.role_claim and self.role_map and self.role_sync_mode != "none")

    @property
    def metadata_url(self) -> str | None:
        """Return the OIDC discovery URL for this connection."""
        if self.issuer_url:
            url = self.issuer_url.rstrip("/")
            return f"{url}/.well-known/openid-configuration"
        return None
