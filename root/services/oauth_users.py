"""Finding or creating the root user behind an OAuth login, retried across
transient database connection errors."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, OperationalError

from root.models import User
from root.models.Invitation import Invitation
from root.services import community
from root.services.invitation_claim import claim_invitation, drop_tenant_member
from shared.database import ROOT_DB_NAME, DatabaseManager
from shared.database.session import get_db_session, session_scope
from shared.env import is_community
from shared.models.APIToken import APIToken
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.UserTOTP import UserTOTP
from shared.observability.logging import get_logger
from shared.security.activity import ensure_enabled

logger = get_logger(__name__)


# OAuth callback retry configuration
OAUTH_CALLBACK_MAX_RETRIES = 3


OAUTH_CALLBACK_RETRY_DELAY = 0.5  # seconds, with exponential backoff


def _find_user(db, provider: str, provider_sub: str, raw_email: str, email: str) -> User | None:
    """The account an IdP login belongs to, deterministically.

    1. The linked provider subject. 2. The email exactly as the IdP sent it (an old
    mixed-case row keeps matching itself), then lowercase. 3. A case-insensitive match,
    only when it is one verified account: never a guess between several, and never
    one whose password and 2FA the unverified-claim step would then wipe.
    """
    if provider_sub:
        user = (
            db.query(User)
            .filter_by(oauth_provider=provider, oauth_provider_sub=provider_sub)
            .first()
        )
        if user is not None:
            return user
    for candidate in dict.fromkeys((raw_email, email)):
        user = db.query(User).filter_by(email=candidate).first()
        if user is not None:
            return user
    rows = (
        db.query(User)
        .filter(func.lower(User.email) == email, User.email_verified.is_(True))
        .limit(2)
        .all()
    )
    return rows[0] if len(rows) == 1 else None


def find_or_create_user(
    db,
    email: str,
    name: str | None,
    provider: str,
    provider_sub: str,
) -> tuple[User, bool]:
    """Find existing user by email or create a new one.

    Returns (user, is_new).
    """
    raw_email = email.strip()
    email = raw_email.lower()  # registration stores lowercase: a miss would skip the rules
    user = _find_user(db, provider, provider_sub, raw_email, email)
    is_new = False
    join = None

    if not user and is_community():
        join = _community_join(db, email)  # 403 when the email may not sign up

    if not user:
        base_name = (name or email.split("@")[0])[:58].strip()
        candidate_name = base_name

        for _attempt in range(10):
            try:
                user = User(
                    name=candidate_name,
                    email=email,
                    password=None,
                    oauth_provider=provider,
                    oauth_provider_sub=provider_sub or None,
                    email_verified=True,  # IdP verified the email
                    # The social buttons sit under "By continuing you agree to
                    # the Terms" — clicking one is the acceptance.
                    terms_accepted_at=datetime.now(UTC),
                )
                db.add(user)
                if join:
                    db.flush()  # the id the membership needs; commits with it
                    join(user)
                db.commit()
                is_new = True
                logger.info(
                    "oauth.root_oauth_created_user",
                    email=email,
                    provider=provider,
                    name=candidate_name,
                )
                break
            except IntegrityError as exc:
                db.rollback()
                err = str(exc).lower()
                if "name" in err or "unique" in err:
                    # Username taken — try with a short random suffix
                    import secrets as _sec

                    candidate_name = f"{base_name}_{_sec.token_hex(2)}"
                    logger.debug(
                        "oauth.oauth_username_collision_retrying_as",
                        base_name=base_name,
                        candidate_name=candidate_name,
                    )
                else:
                    raise
        else:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Could not create user account — username conflict persists.",
            )
    elif is_community():
        _link_community_account(db, user, provider, provider_sub)
    else:
        changed = False
        if not user.email_verified:
            _claim_unverified_account(db, user, provider)
            changed = True
        if not user.oauth_provider:
            user.oauth_provider = provider
            changed = True
        if provider_sub and not user.oauth_provider_sub:
            user.oauth_provider_sub = provider_sub
            changed = True
        if changed:
            db.commit()

    return user, is_new


def _refuse(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


def _community_join(db, email: str):
    """How an unknown email enters the community: ``join(user)``, or 403.

    A pending invitation addressed to the email wins (its roles); else the
    ``OAUTH_OIDC_DEFAULT_ROLE`` role, if it exists.
    """
    invitation = (
        db.query(Invitation)
        .filter(
            func.lower(Invitation.invited_name) == email,
            Invitation.used.is_(False),
            Invitation.expires_at > datetime.now(UTC),
        )
        .order_by(Invitation.id)
        .first()
    )
    if invitation:
        token = invitation.token
        return lambda user: claim_invitation(db, token, user)

    role_name = os.getenv("OAUTH_OIDC_DEFAULT_ROLE", "").strip()
    namespace = community.get_namespace(db)
    if role_name:
        with session_scope(namespace.name) as tenant_session:
            known = tenant_session.query(Role).filter_by(name=role_name).first() is not None
        if known:
            return lambda user: _join_with_role(db, namespace, user, role_name)
    raise _refuse("sso_signup_not_allowed")


def _join_with_role(db, namespace, user: User, role_name: str) -> None:
    user.namespaces.append(namespace)
    with session_scope(namespace.name) as tenant_session:
        role = tenant_session.query(Role).filter_by(name=role_name).one()
        tenant_session.add(NamespaceUser(name=user.name, user_id=user.id, roles=[role]))
        tenant_session.commit()
    ns_name, name, user_id = namespace.name, user.name, user.id
    try:
        db.commit()
    except Exception:
        drop_tenant_member(ns_name, name, user_id)  # no orphan row blocking a retry
        raise


def _link_community_account(db, user: User, provider: str, provider_sub: str) -> None:
    """Sign an existing account in, or 403.

    Community emails are not verified (members change them freely), so an
    email match alone proves nothing: the IdP must be the one already linked,
    or the account must have no other way in (no password, no linked subject).
    """
    ensure_enabled(user)  # a disabled account gets no subject stored either
    if provider_sub and user.oauth_provider == provider and user.oauth_provider_sub == provider_sub:
        return
    if provider_sub and not user.password and not user.oauth_provider_sub:
        user.oauth_provider = provider
        user.oauth_provider_sub = provider_sub
        db.commit()
        return
    logger.warning("oauth.sso_account_conflict", user_id=user.id, provider=provider)
    raise _refuse("sso_account_conflict")


def _claim_unverified_account(db, user: User, provider: str) -> None:
    """Hand an account whose email was never verified to the IdP-proven owner.

    Whoever registered it never proved the address is theirs (an attacker can
    pre-register a victim's email and wait for them to sign in with Google).
    The IdP just proved it, so the registrant's way in is removed: password,
    2FA, API tokens, and every JWT already issued (token_version).
    """
    user.password = None
    user.email_verified = True
    user.token_version = (user.token_version or 0) + 1
    db.query(UserTOTP).filter_by(user_id=user.id).delete()
    db.query(APIToken).filter_by(user_id=user.id).update({"is_active": False})
    logger.warning("oauth.unverified_account_claimed", user_id=user.id, provider=provider)


def is_database_connection_error(exc: Exception) -> bool:
    """Check if an exception is a database connection error that should be handled gracefully."""
    error_str = str(exc).lower()
    error_type_name = type(exc).__name__.lower()

    # Check for common connection errors
    connection_errors = {
        "adminshutdown",  # psycopg.errors.AdminShutdown
        "administratorshutdown",
        "operationalerror",
        "connection refused",
        "could not connect",
        "could not",
        "connection reset",
        "connection closed",
        "timeout",
        "disconnected",
    }

    return any(err in error_str or err in error_type_name for err in connection_errors)


async def find_or_create_user_with_retry(
    email: str,
    name: str | None,
    provider: str,
    provider_sub: str,
    max_retries: int = OAUTH_CALLBACK_MAX_RETRIES,
) -> tuple[User, bool]:
    """
    Find or create a user with retry logic for transient database connection errors.

    Implements exponential backoff to handle temporary database unavailability.

    Returns (user, is_new).

    Raises:
        Last exception if all retries are exhausted.
    """
    last_exception = None

    for attempt in range(max_retries):
        try:
            # Dispose and recreate engine on retry to clear stale connections
            if attempt > 0:
                DatabaseManager.dispose_engine(ROOT_DB_NAME)

            for root_db in get_db_session(ROOT_DB_NAME):
                user, is_new = find_or_create_user(
                    root_db,
                    email,
                    name,
                    provider,
                    provider_sub,
                )
                return user, is_new

        except OperationalError as e:
            last_exception = e

            if is_database_connection_error(e):
                if attempt < max_retries - 1:
                    # Exponential backoff: 0.5s, 1s, 2s, etc.
                    delay = OAUTH_CALLBACK_RETRY_DELAY * (2**attempt)
                    logger.warning(
                        "oauth.oauth_callback_database_connection_error",
                        value=attempt + 1,
                        max_retries=max_retries,
                        delay=delay,
                        name=type(e).__name__,
                    )
                    await asyncio.sleep(delay)
                    continue
                else:
                    logger.error(
                        "oauth.oauth_callback_database_connection_error", max_retries=max_retries
                    )
                    raise
            else:
                # Not a connection error, re-raise immediately
                raise
        except Exception:
            # Other exceptions, re-raise immediately without retry
            raise

    # If we get here, raise the last exception
    if last_exception:
        raise last_exception
    raise RuntimeError("Unexpected error in find_or_create_user_with_retry")
