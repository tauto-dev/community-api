"""
User model for root database.
Global user identity - lives in root database only.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Table,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from shared.database.search_index import trigram_index
from shared.models.bases import RootBase

if TYPE_CHECKING:
    from shared.models.Namespace import Namespace

user_namespaces = Table(
    "user_namespaces",
    RootBase.metadata,
    Column("user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column(
        "namespace_id",
        Integer,
        ForeignKey("namespaces.id", ondelete="CASCADE"),
        primary_key=True,
        # The primary key leads with user_id, so "members of a namespace" and
        # the cascade on namespace delete need their own index.
        index=True,
    ),
)


class User(RootBase):
    __tablename__ = "users"
    # Admin console search (email or name contains).
    __table_args__ = (
        trigram_index("ix_users_email_trgm", "email"),
        trigram_index("ix_users_name_trgm", "name"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    email: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    password: Mapped[str | None] = mapped_column(String(256), nullable=True, default=None)

    # SSO / OIDC fields (NULL for local-auth users)
    oauth_provider: Mapped[str | None] = mapped_column(String(32), nullable=True, default=None)
    oauth_provider_sub: Mapped[str | None] = mapped_column(String(256), nullable=True, default=None)

    # Email verification.
    # `server_default` mirrors what the migration chain already applied
    # (d1e2f3a4b5c6). Without it the model and the chain disagree, autogenerate
    # proposes dropping the database default, and any insert that bypasses the
    # ORM — raw SQL, COPY, a backfill in a later migration — would violate the
    # NOT NULL. The Python-side `default` governs ORM inserts and stays.
    email_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    # Incremented on password change or email change to invalidate all prior JWTs.
    token_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )

    # Platform operator access (the admin console). Distinct from any namespace
    # role; granted and revoked only through `admin.cli`.
    is_platform_admin: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Set by a platform admin to block every sign-in path; NULL = active.
    disabled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    # Terms of Service acceptance, kept as proof for consumer disputes.
    # `terms_version` is the front's LEGAL_TERMS_VERSION (the Terms' date) when
    # the sign-up form sent it; social sign-ups record only the timestamp — the
    # version in force at that instant is the latest one dated before it.
    # NULL for accounts created before acceptance was recorded.
    terms_accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    terms_version: Mapped[str | None] = mapped_column(String(32), nullable=True, default=None)

    # Per-user UI state that is not worth its own table: currently only
    # `tableColumns`, mapping a resource type to the columns that user chose to
    # display, e.g. {"tableColumns": {"hosts": ["name", "ip"]}}.
    #
    # JSONB on Postgres, plain JSON elsewhere so the unit suite can build this
    # schema on SQLite. The variant is not cosmetic: `json` has no equality
    # operator, so Alembic's server-default comparison fails outright on it and
    # the schema-parity check cannot run.
    ui_preferences: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
        default_factory=dict,
        server_default=text("'{}'"),
    )

    @property
    def has_local_password(self) -> bool:
        """True when the user has a real local password (not OAuth/OTP-only)."""
        return self.password is not None

    namespaces: Mapped[list[Namespace]] = relationship(
        "Namespace",
        secondary=user_namespaces,
        backref="users",
        default_factory=list,
    )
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

    @property
    def is_sso_user(self) -> bool:
        """Return True if this user authenticates via SSO/OIDC."""
        return self.oauth_provider is not None
