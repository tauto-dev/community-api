"""
Credential Model

Stores credentials for Ansible operations within a tenant.
Supports two types:
- 'server': SSH credentials for host access (username, password, root_password, key)
- 'git': Git credentials for repository access (username, token)
- 'vault': ansible-vault password (password; username is the optional vault ID)
- 'galaxy': a Galaxy / Private Automation Hub server (url; token)
- 'aws', 'azure', 'gcp', 'vmware': cloud accounts for dynamic inventory sources
  (secrets in the existing columns, non-secret settings in ``inputs``; see
  ``tenant/services/cloud_credentials.py`` for the mapping)
- 'hashicorp_vault', 'aws_secrets_manager': secret stores. Any other
  credential's secret field can be read from one when a run starts instead of
  being stored here (``CredentialInputSource``, tenant/services/credential_secrets.py).
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from sqlalchemy import JSON, DateTime, Enum, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from tenant.models import Base


class CredentialType(StrEnum):
    """Enumeration of credential types."""

    SERVER = "server"
    GIT = "git"
    VAULT = "vault"
    GALAXY = "galaxy"
    AWS = "aws"
    AZURE = "azure"
    GCP = "gcp"
    VMWARE = "vmware"
    # Secret stores other credentials read fields from (tenant/services/credential_secrets.py)
    HASHICORP_VAULT = "hashicorp_vault"
    AWS_SECRETS_MANAGER = "aws_secrets_manager"


SECRET_STORE_TYPES = (CredentialType.HASHICORP_VAULT, CredentialType.AWS_SECRETS_MANAGER)


class Credential(Base):
    """Credential for Ansible operations - supports server (SSH) and git types."""

    __tablename__ = "credentials"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default="")
    type: Mapped[CredentialType] = mapped_column(
        Enum(CredentialType, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=CredentialType.SERVER,
    )
    description: Mapped[str] = mapped_column(String(1024), default="")
    # Common field
    username: Mapped[str] = mapped_column(String(64), default="")
    # Server-specific fields (SSH)
    password: Mapped[str] = mapped_column(String(256), default="")
    root_password: Mapped[str] = mapped_column(String(256), default="")
    # Text, not String(n): the value is Fernet-encrypted, which grows it by a
    # third, and a 4096-bit RSA private key no longer fit in 4096 characters.
    key: Mapped[str] = mapped_column(Text, default="")
    # Git and galaxy field
    token: Mapped[str] = mapped_column(String(512), default="")
    # Galaxy server URL (not a secret)
    url: Mapped[str] = mapped_column(String(512), default="", server_default="")
    # SSO token endpoint (galaxy, optional): Red Hat's hosted Automation Hub
    # exchanges the offline token there for an access token.
    auth_url: Mapped[str] = mapped_column(String(512), default="", server_default="")
    # Non-secret settings of cloud types (azure tenant/subscription, gcp
    # project, vmware host/validate_certs). Never holds a secret.
    inputs: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        default_factory=dict,
        server_default="{}",
    )
    # Audit fields
    createdBy: Mapped[str] = mapped_column(String(64), default="")
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    updatedBy: Mapped[str] = mapped_column(String(64), default="")
    updatedAt: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), init=False
    )

    # Fields read from a secret store when a run starts.
    input_sources: Mapped[list[CredentialInputSource]] = relationship(
        "CredentialInputSource",
        foreign_keys="CredentialInputSource.credential_id",
        cascade="all, delete-orphan",
        lazy="selectin",
        default_factory=list,
    )

    @property
    def is_server_credential(self) -> bool:
        """Check if this is a server (SSH) credential."""
        return self.type == CredentialType.SERVER

    @property
    def is_git_credential(self) -> bool:
        """Check if this is a git credential."""
        return self.type == CredentialType.GIT


class CredentialInputSource(Base):
    """One secret field of a credential, read from a secret store at run time."""

    __tablename__ = "credential_input_sources"
    __table_args__ = (UniqueConstraint("credential_id", "field"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    credential_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("credentials.id", ondelete="CASCADE"), index=True, init=False
    )
    field: Mapped[str] = mapped_column(String(32))
    # The store (hashicorp_vault / aws_secrets_manager credential). RESTRICT: a
    # store in use can't be deleted from under the credentials that read it.
    source_credential_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("credentials.id", ondelete="RESTRICT"), index=True
    )
    # Vault: the secret's path under the KV v2 mount; AWS: the secret's name or ARN.
    path: Mapped[str] = mapped_column(String(512))
    # The key inside the secret; "" = the whole value (AWS SecretString).
    key: Mapped[str] = mapped_column(String(255), default="", server_default="")
    # "" = latest. Vault: a version number; AWS: a version id.
    version: Mapped[str] = mapped_column(String(64), default="", server_default="")

    source: Mapped[Credential] = relationship(
        "Credential", foreign_keys=[source_credential_id], lazy="selectin", init=False
    )
