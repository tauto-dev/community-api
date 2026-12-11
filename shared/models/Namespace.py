"""
Namespace model for root database.
Tenant/namespace registry - each namespace has its own isolated database.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import (
    Boolean,
    CursorResult,
    DateTime,
    Integer,
    LargeBinary,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from shared.crypto.fernet import fernet_cipher
from shared.database.engine import root_db_name
from shared.database.search_index import trigram_index
from shared.database.session import session_scope
from shared.models.bases import RootBase
from shared.observability.logging import get_logger

if TYPE_CHECKING:
    from shared.models.User import User

logger = get_logger(__name__)


class RoleCreationError(Exception):
    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


class Namespace(RootBase):
    """
    Tenant/namespace registry. Each namespace has its own isolated database.
    The 'name' field doubles as the database name.
    """

    __tablename__ = "namespaces"
    # Admin console search (name contains).
    __table_args__ = (trigram_index("ix_namespaces_name_trgm", "name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    token: Mapped[str] = mapped_column(String(256), unique=True, nullable=False, init=False)
    require_2fa: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    createdBy: Mapped[str | None] = mapped_column(String(64), default=None)
    # The creator's account id: what creator checks compare (a name can change hands).
    created_by_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=None, comment="root users.id of the creator"
    )
    # This namespace's Fernet data key, encrypted ("wrapped") by the master key:
    # tenant secrets are encrypted with it (shared.crypto.fernet). Cleared at
    # purge, which makes the tenant's encrypted data unreadable.
    data_key: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)

    # ── Branding ─────────────────────────────────────────────────────────────
    # The slug above is the tenant DB / k8s namespace / URL, so it cannot be
    # renamed; this is the label people see. NULL = show the slug.
    display_name: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    # Company logo (PNG/JPEG, validated at upload, see root.services.namespace_branding).
    # Deferred: namespace rows are loaded everywhere, the bytes only by the logo routes.
    logo_data: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True, default=None, deferred=True
    )
    logo_content_type: Mapped[str | None] = mapped_column(String(16), nullable=True, default=None)
    # sha256 prefix of logo_data: the HTTP ETag and the cache-busting URL version.
    logo_etag: Mapped[str | None] = mapped_column(String(32), nullable=True, default=None)
    logo_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    # ── Lifecycle ────────────────────────────────────────────────────────────
    # State is derived from these columns rather than stored as an enum, so a
    # partially-completed transition is always readable:
    #   active   → orphaned_at IS NULL
    #   orphaned → orphaned_at set, purge_after NULL   (billing still closing)
    #   closed   → purge_after set                     (retention running)
    #   purged   → row gone
    orphaned_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, init=False, default=None
    )
    orphan_reason: Mapped[str | None] = mapped_column(
        String(16), nullable=True, init=False, default=None
    )
    # Set once billing issued the final invoice; starts the retention clock.
    billing_closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, init=False, default=None
    )
    purge_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, init=False, default=None
    )
    # sha256 of the single-use restore token mailed to `restore_email`; never
    # the token itself, so an intruder in this table cannot revive a namespace.
    restore_token_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, init=False, default=None
    )
    restore_email: Mapped[str | None] = mapped_column(
        String(128), nullable=True, init=False, default=None
    )

    if TYPE_CHECKING:
        # Reverse side of ``User.namespaces`` (``backref="users"``). Declared for
        # typing only — SQLAlchemy creates the real InstrumentedList at mapper
        # configuration. A bare annotation here would make the dataclass mapper
        # treat it as an ``__init__`` field, so it is exposed as a property that
        # exists for the type checker alone.
        @property
        def users(self) -> list[User]: ...

    def __post_init__(self):
        cipher = fernet_cipher()  # FERNET_SECRET_KEY, read now; RuntimeError when unset
        self.token = cipher.encrypt((self.name or "").encode()).decode()

    # No `create()` here on purpose. Provisioning goes through
    # `root.services.tenant_provisioner.TenantProvisioner.provision_tenant`,
    # which runs the Alembic chain. The `metadata.create_all()` version this
    # replaced stamped each new database with the models as they looked on the
    # day it was created and left no `alembic_version` row, so the chain was
    # later skipped wholesale — which is why the oldest tenant databases are
    # missing foreign keys and have naive timestamp columns.

    def add_user(self, user):
        """
        Add a user to the namespace
        """

        def _do(session):
            session.add(user)
            session.commit()

        try:
            assert self.name, "namespace has no name"
            with session_scope(self.name) as session:
                _do(session)
        except Exception as e:
            raise Exception(f"OperationalError occurred while adding user to namespace: {e}") from e

    def add_role(self, role):
        """
        Add a role to the namespace
        """
        from shared.models.Role import Role

        try:
            assert self.name, "namespace has no name"
            with session_scope(self.name) as session:
                check_duplicate = session.query(Role).filter_by(name=role.name).first()
                if check_duplicate:
                    raise RoleCreationError("That role already exists", code=409)
                session.add(role)
                session.commit()
        except RoleCreationError:
            raise
        except Exception as e:
            raise RoleCreationError(
                f"OperationalError occurred while adding role to the database: {e}",
                code=500,
            ) from e

    @classmethod
    def remove_user(
        cls,
        username: str,
        namespace_name: str,
        reason: str = "abandoned",
        departed_email: str | None = None,
    ):
        """
        Revoke a user's access to a namespace.
        - Removes the user_namespaces association in root DB
        - Deactivates all API tokens for this user+namespace
        - Invalidates the user's namespace cache

        ``reason`` and ``departed_email`` are forwarded to
        :meth:`orphan_if_empty` for the case where this was the last member.
        The defaults describe a third-party removal, where nobody is entitled to
        a restore link. Self-departure paths (``leave``, ``DELETE /users/me``)
        pass ``reason="left"`` and the departing member's own address — the one
        address that *is* a legitimate restore recipient.
        """
        from shared.cache import NamespaceCache
        from shared.models.APIToken import APIToken
        from shared.models.User import User

        with session_scope(root_db_name()) as root_db:
            root_user = root_db.query(User).filter_by(name=username).first()
            if not root_user:
                return

            namespace = root_db.query(cls).filter_by(name=namespace_name).first()
            if not namespace:
                return

            # Remove namespace association
            if namespace in root_user.namespaces:
                root_user.namespaces.remove(namespace)

            # Deactivate all API tokens for this user in this namespace
            root_db.query(APIToken).filter(
                APIToken.user_id == root_user.id,
                APIToken.namespace_id == namespace.id,
            ).update({"is_active": False})

            root_db.commit()

            # Invalidate the user's namespace cache
            NamespaceCache.invalidate_user(root_user.id)

        logger.info("namespace.revoked_namespace_access", user=username, namespace=namespace_name)

        # That may have been the last member. Checked here rather than in each
        # caller: every removal path — tenant-side (single, bulk, delete-all)
        # and root-side self-departure (leave, account deletion) — funnels
        # through this method.
        cls.orphan_if_empty(namespace_name, reason=reason, departed_email=departed_email)

    @classmethod
    def orphan_if_empty(
        cls,
        namespace_name: str,
        reason: str = "abandoned",
        departed_email: str | None = None,
    ) -> bool:
        """Claim *namespace_name* as orphaned when its last member just unbound.

        Returns ``True`` only for the caller that made the claim.

        The count and the write are one conditional ``UPDATE`` on purpose. Two
        replicas removing the last two members concurrently would both read
        "zero members left" under a read-then-write, and the second would
        restart a retention clock the first had already started. ``orphaned_at
        IS NULL`` in the predicate makes the claim idempotent, and the
        ``NOT EXISTS`` subquery is evaluated by Postgres against the same
        snapshot as the write.

        Callers invoke this *after* committing their own membership removal —
        an uncommitted removal is invisible to this statement's snapshot, so a
        namespace would simply stay active until the next unbind.

        *departed_email* records who left, and is only ever passed for a
        **self-initiated** departure (``leave``, ``DELETE /users/me``). It is the
        reaper's fallback recipient for the restore link when the namespace's
        creator no longer has an account. Deliberately not recorded for
        admin-initiated removals: a member who was expelled must not be handed a
        link that resurrects the namespace they were removed from. Parked in
        ``restore_email`` because that column is unused until the close, which
        is where it is either confirmed or overwritten with the creator's
        address.
        """
        from shared.env import is_community

        if is_community():
            return False  # the built-in namespace is never orphaned
        with session_scope(root_db_name()) as root_db:
            result = root_db.execute(
                text(
                    "UPDATE namespaces SET orphaned_at = now(), orphan_reason = :reason, "
                    "       restore_email = :departed_email "
                    " WHERE name = :name AND orphaned_at IS NULL "
                    "   AND NOT EXISTS (SELECT 1 FROM user_namespaces un "
                    "                    WHERE un.namespace_id = namespaces.id)"
                ),
                {"name": namespace_name, "reason": reason, "departed_email": departed_email},
            )
            root_db.commit()
            claimed = bool(cast("CursorResult[Any]", result).rowcount)

        if claimed:
            logger.info("namespace.orphaned", namespace=namespace_name, reason=reason)
        return claimed

    @classmethod
    def unorphan(cls, namespace_name: str) -> bool:
        """Cancel a pending closure — a member exists again, or a restore link was used.

        Clears the whole lifecycle block including the restore token: a token
        that already did its job must not work twice.
        """
        with session_scope(root_db_name()) as root_db:
            result = root_db.execute(
                text(
                    "UPDATE namespaces SET orphaned_at = NULL, orphan_reason = NULL, "
                    "       billing_closed_at = NULL, purge_after = NULL, "
                    "       restore_token_hash = NULL, restore_email = NULL "
                    " WHERE name = :name AND orphaned_at IS NOT NULL"
                ),
                {"name": namespace_name},
            )
            root_db.commit()
            restored = bool(cast("CursorResult[Any]", result).rowcount)

        if restored:
            logger.info("namespace.unorphaned", namespace=namespace_name)
        return restored

    def remove_role(self):
        pass
