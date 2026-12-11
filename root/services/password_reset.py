"""Community: an administrator hands a member a single-use password-reset link.

No email exists in community, so the link is the delivery channel. Redis holds
``pwreset:{sha256(token)}`` -> JSON ``{user_id, actor_id}`` (the token itself is
never stored) and a pointer ``pwreset:user:{id}`` -> current hash, so a new link
cancels the old one.
Redis is shared by every replica; ``GETDEL`` makes use single and atomic.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from root.services import audit_events, community
from root.services.account_security import (
    _check_bcrypt_bytes,
    _check_new_password,
    _hash_new_password,
)
from shared.cache.client import get_redis
from shared.database.session import session_scope
from shared.env import configured_frontend_url
from shared.models.User import User
from shared.observability.logging import get_logger
from shared.security.delegation import ensure_can_assign, grantable_flags
from shared.security.namespace_rbac import (
    authorize_namespace,
    find_member,
    has_resource_permission,
)
from shared.security.otp import _consume as compare_and_delete
from shared.security.user_sessions import end_sessions

logger = get_logger(__name__)

TTL_SECONDS = 86400
INVALID = "reset_link_invalid"


def _key(token: str) -> str:
    return f"pwreset:{hashlib.sha256(token.encode()).hexdigest()}"


def _pointer(user_id: int) -> str:
    return f"pwreset:user:{user_id}"


def create_link(db: Session, actor: User, target_user_id: int) -> tuple[str, datetime]:
    ns = community.get_namespace(db)
    assert ns.name is not None
    actor_member = authorize_namespace(actor, ns.name, ["namespace_users"], "w")
    if target_user_id == actor.id:  # would skip the current-password and 2FA checks
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="cannot_reset_own_password"
        )
    with session_scope(ns.name) as tenant:
        target = find_member(tenant, target_user_id)
        if target is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        try:
            ensure_can_assign(target.roles or [], grantable_flags(actor_member.roles))
        except HTTPException as exc:  # a stable code for the dialog; the detail names roles
            raise HTTPException(
                status_code=exc.status_code, detail="cannot_grant_target_roles"
            ) from exc
    user = db.query(User).filter_by(id=target_user_id).first()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if user.disabled_at is not None:  # a reset must not reactivate a disabled account
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="user_disabled")

    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    redis = get_redis()
    redis.setex(
        _key(token), TTL_SECONDS, json.dumps({"user_id": target_user_id, "actor_id": actor.id})
    )
    # One atomic swap of the pointer: whoever swaps last owns it, and each swapper
    # deletes exactly the link it displaced, so interleaved creates leave one live link.
    old = redis.set(_pointer(target_user_id), digest, ex=TTL_SECONDS, get=True)
    old = old.decode() if isinstance(old, bytes) else old
    if old and old != digest:
        redis.delete(f"pwreset:{old}")

    audit_events.record(db, actor, "password_reset.link_created", "user", target_user_id)
    db.commit()
    logger.info("password_reset.link_created", target_user_id=target_user_id)
    return (
        f"{configured_frontend_url()}/authentication/reset/{token}",
        datetime.now(UTC) + timedelta(seconds=TTL_SECONDS),
    )


def _actor_still_allowed(db: Session, actor_id: int, target_id: int) -> bool:
    """Re-check at redemption: the link is only as good as its creator's rights now."""
    actor = db.query(User).filter_by(id=actor_id).first()
    if actor is None or actor.disabled_at is not None:
        return False
    ns = community.get_namespace(db)
    assert ns.name is not None
    with session_scope(ns.name) as tenant:
        member = find_member(tenant, actor_id, active_only=True)
        target = find_member(tenant, target_id)
        if member is None or target is None:
            return False
        if not has_resource_permission(member, "namespace_users", "w"):
            return False
        try:
            ensure_can_assign(target.roles or [], grantable_flags(member.roles))
        except HTTPException:
            return False
    return True


def consume(db: Session, token: str, new_password: str) -> None:
    new_password = new_password.strip()
    # Before GETDEL: a rejected password must not burn the link.
    _check_new_password(new_password)
    _check_bcrypt_bytes(new_password)
    redis = get_redis()
    raw = redis.getdel(_key(token))
    user = None
    allowed = False
    if raw is not None:
        payload = json.loads(raw)
        user = db.query(User).filter_by(id=payload["user_id"]).first()
        if user is not None and user.disabled_at is None:
            allowed = _actor_still_allowed(db, payload["actor_id"], user.id)
            if not allowed:
                logger.warning("password_reset.link_revoked_authz", user_id=user.id)
    if not allowed or user is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=INVALID)

    user.password = _hash_new_password(user.id, new_password)
    end_sessions(db, user.id)  # TOTP is left as it is
    # Drop the pointer only if it is still ours: a newer link may have replaced it.
    compare_and_delete(redis, _pointer(user.id), hashlib.sha256(token.encode()).hexdigest())
    audit_events.record(db, user, "password_reset.used", "user", user.id)
    db.commit()
    logger.info("password_reset.used", user_id=user.id)
