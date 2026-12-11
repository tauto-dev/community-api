"""Ending a user's live sessions, and the community last-admin lock.

Shared by root (password reset, account deletion) and tenant (role changes):
neither app may import the other.
"""

from contextlib import contextmanager

from fastapi import HTTPException, status
from sqlalchemy import update
from sqlalchemy.orm import Session

from shared.database import ROOT_DB_NAME
from shared.database.locks import advisory_lock, lock_key
from shared.env import is_community
from shared.models.APIToken import APIToken
from shared.models.User import User
from shared.security.oidc_token_store import delete_all_refresh_tokens_for_user


def end_sessions(db: Session, user_id: int) -> None:
    """Invalidate every JWT (``token_version`` bump), API token and OIDC refresh
    token of the user. Flushes only; the caller commits."""
    db.execute(update(User).where(User.id == user_id).values(token_version=User.token_version + 1))
    db.execute(update(APIToken).where(APIToken.user_id == user_id).values(is_active=False))
    db.flush()
    delete_all_refresh_tokens_for_user(user_id)


@contextmanager
def community_admin_lock(namespace: str | None = None):
    """Serialise every change that can drop the last ``roles:w`` holder.

    Community: one instance-wide lock. Cloud: one lock per *namespace* (the key SCIM
    already used), so UI removals, role changes and SCIM deprovisioning exclude each
    other; without a namespace, cloud yields untouched. 503 when the lock times out."""
    if is_community():
        key = lock_key("community:last_admin")
    elif namespace:
        key = lock_key(f"scim:last_admin:{namespace}")
    else:
        yield
        return
    with advisory_lock(ROOT_DB_NAME, key) as held:
        if not held:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Another administrator change is in progress, retry shortly",
            )
        yield
