"""Root social login (Google/GitHub/Microsoft): sign the IdP's verified user in."""

from __future__ import annotations

from fastapi import HTTPException, status

from root.models import User
from root.services.audit_events import record_sign_in
from root.services.oauth_users import find_or_create_user_with_retry
from shared.cache import NamespaceCache
from shared.database import ROOT_DB_NAME
from shared.database.session import get_db_session
from shared.security.two_factor import check_2fa_requirement


async def sign_in(
    email: str,
    name: str | None,
    provider_type: str,
    provider_sub: str,
    secret_key: str,
    ip: str | None = None,
) -> tuple[int, dict]:
    """Find or create the user, then return ``(user_id, login response)``.

    The login response is ``check_2fa_requirement``'s: a JWT, or a partial
    token when 2FA is required or must be set up.
    """
    user, _ = await find_or_create_user_with_retry(email, name, provider_type, provider_sub)
    NamespaceCache.invalidate_user(user.id)

    # find_or_create_user_with_retry closes its session, leaving ``user``
    # detached: re-fetch so the 2FA check can load its namespaces.
    for db in get_db_session(ROOT_DB_NAME):
        fresh_user = db.get(User, user.id)
        if not fresh_user:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="User not found after OAuth",
            )
        record_sign_in(db, fresh_user, provider_type, ip)
        return user.id, check_2fa_requirement(fresh_user, db, secret_key)
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database unavailable"
    )
