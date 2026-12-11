"""Session lifecycle: logout (including IdP logout) and token refresh."""

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, status

from root.dependencies import RootDB
from root.routes.v1 import auth
from root.schemas.auth import (
    TokenRefreshResponse,
)
from root.schemas.common import LogoutResponse
from shared.cache import NamespaceCache
from shared.env import is_community
from shared.observability.logging import get_logger
from shared.security import sso_session_hook
from shared.security.activity import mark_active
from shared.security.auth import CurrentUser
from shared.security.jwt import (
    blacklist_token,
    create_jwt_token,
    session_max_age_seconds,
    session_started_at,
)
from shared.security.sso_verification import forget_sso_login, last_sso_login

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

_REFRESH_GRACE_SECONDS = 30


def _last_sso(user_id: int | None) -> tuple[str | None, int | None]:
    """The namespace SSO this user last passed (recorded by the tenant callback)."""
    if not user_id:
        return None, None
    try:
        last = last_sso_login(user_id)
    except Exception:  # noqa: BLE001 — a lost marker only skips IdP refresh/logout
        logger.exception("auth.last_sso_lookup_failed", user=user_id)
        return None, None
    return last if last else (None, None)


@router.post("/logout", response_model=LogoutResponse)
def logout(request: Request):
    """
    Logout endpoint. Clears session, blacklists the current JWT, and cleans up SSO tokens.

    When the user logged in via SSO, returns ``idp_logout_url`` so the frontend
    can redirect to the IdP's ``end_session_endpoint`` for full Single Log-Out (SLO).
    """
    user_id = request.session.get("user_id")
    sso_namespace, sso_connection_id = _last_sso(user_id)

    # Blacklist the current JWT so it cannot be reused after logout
    authorization = request.headers.get("Authorization", "")
    if authorization.startswith("Bearer ") and not authorization.startswith("Bearer tauto_"):
        raw_token = authorization[7:]
        try:
            from shared.security.jwt import blacklist_token

            blacklist_token(raw_token, request.app.state.secret_key)
        except Exception:
            # Logout still succeeds, but the token stays valid until it expires.
            logger.warning("auth.logout_blacklist_failed", user=user_id, exc_info=True)

    # Build IdP logout URL BEFORE clearing the session
    idp_logout_url: str | None = None
    if user_id and sso_namespace and sso_connection_id:
        try:
            from urllib.parse import urlencode

            from shared.security.oidc_token_store import (
                delete_all_id_token_hints_for_user,
                get_id_token_hint,
            )

            id_token_hint, end_session_endpoint = get_id_token_hint(
                user_id,
                sso_namespace,
                sso_connection_id,
            )
            if end_session_endpoint and id_token_hint:
                # Do NOT include post_logout_redirect_uri — it requires registration
                # in Keycloak and would cause "Invalid redirect URI" errors.
                # The id_token_hint alone is sufficient to identify and invalidate
                # the Keycloak session.  The frontend fires this as a background
                # server-side request so the user is never redirected to Keycloak.
                idp_logout_url = (
                    f"{end_session_endpoint}?{urlencode({'id_token_hint': id_token_hint})}"
                )
        except Exception:
            logger.warning("auth.logout_idp_url_failed", user=user_id, exc_info=True)

    try:
        request.session.clear()
        if user_id:
            NamespaceCache.invalidate_user(user_id)
            # Clean up stored SSO tokens (refresh + id_token_hint)
            try:
                from shared.security.oidc_token_store import (
                    delete_all_id_token_hints_for_user,
                    delete_all_refresh_tokens_for_user,
                )

                delete_all_refresh_tokens_for_user(user_id)
                delete_all_id_token_hints_for_user(user_id)
                forget_sso_login(user_id)
            except Exception:
                # Stored refresh tokens would outlive the logout.
                logger.warning("auth.logout_sso_cleanup_failed", user=user_id, exc_info=True)
    except Exception:
        logger.warning("auth.logout_session_clear_failed", user=user_id, exc_info=True)
    auth._record_auth_event("logout")
    return {"message": "Logged out successfully", "idp_logout_url": idp_logout_url}


@router.post("/refresh", response_model=TokenRefreshResponse)
async def refresh_token(
    request: Request,
    user: CurrentUser,
    db: RootDB,
):
    """
    Refresh JWT token.

    Issues a new JWT with a fresh expiration if the current token is still valid.
    The user must have an active server-side session (Redis).
    This implements a sliding session: as long as the user is active
    within the token lifetime, their session extends indefinitely.

    For SSO users, the OIDC refresh token is validated against the IdP
    before issuing a new Tauto JWT. If the OIDC refresh fails (token
    revoked, expired, or missing), a 401 is returned and the user must
    re-authenticate via SSO. On success, the SSO verification TTL is
    extended and roles are re-synced if role mapping is enabled.
    """
    # Verify user has an active server-side session
    session_user_id = request.session.get("user_id")
    if not session_user_id or session_user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="No active session",
        )

    secret_key = request.app.state.secret_key
    # Sliding, but not forever: every refresh carries the original sign-in
    # time (``sat``), and past SESSION_MAX_AGE_HOURS the user signs in again.
    authorization = request.headers.get("Authorization", "")
    old_token = authorization[7:] if authorization.startswith("Bearer ") else ""
    # Only a session token can be refreshed, and it must carry its sign-in
    # time: anything else (an API token, a cookie-only request, a token from
    # before ``sat`` existed) would otherwise start a new session lifetime.
    started = (
        session_started_at(old_token, secret_key)
        if old_token and not old_token.startswith("tauto_")
        else None
    )
    now = int(datetime.now(UTC).timestamp())
    if started is None or now - started > session_max_age_seconds():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired, please sign in again",
        )
    token, exp_ms = create_jwt_token(
        user.id,
        secret_key,
        token_version=getattr(user, "token_version", 0),
        session_started_at=started,
    )
    mark_active(db, user.id)
    # SSO users: the cloud hook renews the IdP session (401 when it rejects).
    sso_namespace, sso_connection_id = _last_sso(user.id)
    if sso_namespace and sso_connection_id:
        hook = sso_session_hook.get()
        if hook is not None:
            await hook.refresh(user, sso_namespace, sso_connection_id)
        elif not is_community():
            # Fail closed: an SSO login with no IdP check must not renew.
            raise RuntimeError("SSO session hook not installed")
        # Community: no IdP to renew against, the JWT renewal proceeds.

    # Renew the session cookie by writing to the session.
    # Starlette's SessionMiddleware only resets the cookie max_age when
    # request.session.is_modified is True. Without this touch the cookie
    # counts down from the original login time and expires independently
    # of the JWT, causing "No active session" 401s on the next refresh.
    request.session["user_id"] = user.id

    # The replaced token stops working once requests already in flight with
    # it are done, so a leaked token can't outlive its refresh.
    if old_token:
        blacklist_token(old_token, secret_key, grace_seconds=_REFRESH_GRACE_SECONDS)

    logger.info("auth.token_refreshed_user", name=user.name)
    return {"data": token, "username": user.name, "exp": exp_ms}
