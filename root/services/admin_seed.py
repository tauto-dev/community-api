"""Bootstrap admin: the admin user from env vars, and its admin role in every
namespace it belongs to. Both run at root API startup and are idempotent."""

import os

from shared.env import is_community
from shared.observability.logging import get_logger
from shared.security.passwords import hash_password, verify_password

logger = get_logger(__name__)


def _community_ignores_bootstrap() -> bool:
    """Platform admin is cloud-only: a community install ignores TAUTO_ADMIN_*."""
    if not is_community():
        return False
    if os.getenv("TAUTO_ADMIN_USERNAME", "").strip():
        logger.warning("community.platform_admin_bootstrap_ignored")
    return True


def seed_admin_user() -> None:
    """Upsert the bootstrap admin user from env vars.

    Reads ``TAUTO_ADMIN_USERNAME``, ``TAUTO_ADMIN_EMAIL``, and
    ``TAUTO_ADMIN_PASSWORD`` from the environment.  If all three are set the
    user is created (or updated) so that a password-based login always works
    after a fresh deployment.

    The function is idempotent: re-running with the same values is a no-op.
    """
    if _community_ignores_bootstrap():
        return
    username = os.getenv("TAUTO_ADMIN_USERNAME", "").strip()
    email = os.getenv("TAUTO_ADMIN_EMAIL", "").strip()
    password = os.getenv("TAUTO_ADMIN_PASSWORD", "").strip()

    if not (username and email and password):
        logger.info(
            "Admin user seeding skipped "
            "(set TAUTO_ADMIN_USERNAME / TAUTO_ADMIN_EMAIL / TAUTO_ADMIN_PASSWORD to enable)"
        )
        return

    try:
        from sqlalchemy.orm import Session as SASession

        from shared.database import ROOT_DB_NAME, DatabaseManager
        from shared.models.User import User

        engine = DatabaseManager.get_engine(ROOT_DB_NAME)
        with SASession(engine) as session:
            user = session.query(User).filter(User.email == email).first()
            hashed = hash_password(password)
            if user is None:
                user = User(
                    name=username,
                    email=email,
                    password=hashed,
                    email_verified=True,
                )
                session.add(user)
                logger.info("app.admin_user_created", username=username, email=email)
            else:
                changed = []
                if user.name != username:
                    user.name = username
                    changed.append("name")
                if user.password is None or not verify_password(password, user.password):
                    # Re-hash whenever the stored hash doesn't match the current env password.
                    user.password = hash_password(password)
                    user.token_version = (user.token_version or 0) + 1
                    changed.append("password")
                if not user.email_verified:
                    user.email_verified = True
                    changed.append("email_verified")
                if changed:
                    logger.info(
                        "app.admin_user_updated",
                        changed=", ".join(changed),
                        username=username,
                        email=email,
                    )
                else:
                    logger.info("app.admin_user_already_up_date", username=username, email=email)
            session.commit()
    except Exception as exc:
        raise RuntimeError(f"Cannot start API: Admin user seeding failed: {exc}") from exc


def seed_admin_namespace_roles() -> None:
    """Ensure the bootstrap admin user has the admin role in all their namespaces.

    Runs at startup after ``seed_admin_user()``.  Idempotent — re-running when
    the role is already assigned is a no-op.  Acts as a break-glass guarantee
    that the platform admin can never be locked out by an SSO sync.
    """
    if is_community():
        return
    username = os.getenv("TAUTO_ADMIN_USERNAME", "").strip()
    if not username:
        return

    try:
        from shared.database import ROOT_DB_NAME
        from shared.database.session import session_scope
        from shared.models.NamespaceUser import NamespaceUser
        from shared.models.Role import Role
        from shared.models.User import User

        # Discover which namespaces the admin user belongs to (root DB).
        ns_names: list[str] = []
        with session_scope(ROOT_DB_NAME) as root_session:
            admin_user = root_session.query(User).filter_by(name=username).first()
            if not admin_user:
                return
            ns_names = [ns.name for ns in admin_user.namespaces if ns.name]
            admin_user_id = admin_user.id

        for ns_name in ns_names:
            try:
                with session_scope(ns_name) as session:
                    admin_role = session.query(Role).filter_by(name="admin").first()
                    if not admin_role:
                        continue
                    ns_user = session.query(NamespaceUser).filter_by(user_id=admin_user_id).first()
                    if not ns_user:
                        continue
                    if admin_role not in ns_user.roles:
                        ns_user.roles.append(admin_role)
                        session.commit()
                        logger.info(
                            "app.admin_role_seeded_namespace", username=username, ns_name=ns_name
                        )
            except Exception as ns_exc:
                logger.warning(
                    "app.failed_seed_admin_role_namespace", ns_name=ns_name, error=ns_exc
                )

    except Exception as exc:
        raise RuntimeError(f"Cannot start API: Admin namespace role seeding failed: {exc}") from exc
