"""Customer app sign-in with Google, GitHub or Microsoft, driven by the front.

Providers come from ``shared.security.social_oauth`` and are enabled by their
env credentials (``OAUTH_{GOOGLE,GITHUB,MICROSOFT}_CLIENT_ID`` / ``_SECRET``,
optional ``OAUTH_MICROSOFT_TENANT``, default ``common``). They need no
namespace; namespace SSO is the tenant API's (``tenant/cloud/routes/sso_auth.py``).

The front's server asks ``start`` for the provider's URL; the provider sends the
browser back to the front (``/authentication/oauth/{provider}/callback``),
whose server posts ``code`` and ``state`` to ``finish``. The browser only calls
``providers``, and nothing travels in a URL but the provider's own code. State,
PKCE and OIDC nonce: ``shared.security.oauth_flow``, the same flow as the admin
console. The IdP app must allow
``{FRONTEND_URL}/authentication/oauth/{provider}/callback``.

Routes:
  GET  /api/v1/auth/oauth/providers           enabled providers (login buttons)
  POST /api/v1/auth/oauth/{provider}/start    authorization URL + state
  POST /api/v1/auth/oauth/{provider}/finish   exchange the code, sign in
"""

from __future__ import annotations

import httpx
from authlib.common.errors import AuthlibBaseError
from authlib.integrations.starlette_client import OAuth
from fastapi import APIRouter, HTTPException, Request, status

from root.schemas.auth import OAuthLoginResponse
from root.schemas.common import OAuthProvidersResponse
from root.services import oauth_login
from root.services.oauth_users import is_database_connection_error
from shared.cache.client import get_redis
from shared.cache.rate_limit_deps import RateLimitDep
from shared.observability.logging import get_logger
from shared.security import oauth_flow, social_oauth
from shared.security.oauth_flow import OAuthFinishRequest, OAuthStartResponse
from shared.web.http import frontend_url, get_client_ip

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/auth/oauth", tags=["oauth"])

# Redis key prefix of the flow state (the admin console uses "admin").
SCOPE = "root"

oauth = OAuth()
# id -> public metadata returned by /providers. Built once at import from env.
_PROVIDERS: dict[str, dict] = {}


def _register_providers() -> None:
    """Register every social provider whose ``OAUTH_{PROVIDER}_CLIENT_*`` pair is set."""
    global oauth
    # A fresh registry: Authlib keeps the first client built for a name, so
    # changed OIDC settings would otherwise be ignored.
    oauth = OAuth()
    _PROVIDERS.clear()
    for provider, (name, spec) in social_oauth.specs().items():
        creds = social_oauth.credentials(provider)
        if not creds:
            logger.info("oauth.provider_not_configured", provider=provider)
            continue
        oauth.register(name=provider, client_id=creds[0], client_secret=creds[1], **spec)
        _PROVIDERS[provider] = {"name": name, "provider_type": provider}
        logger.info("oauth.provider_registered", provider=provider)


_register_providers()


def _client(provider: str):
    if provider not in _PROVIDERS:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown provider")
    return oauth.create_client(provider)


def _redirect_uri(request: Request, provider: str) -> str:
    return f"{frontend_url(request)}/authentication/oauth/{provider}/callback"


def _refused(detail: str) -> HTTPException:
    # The front shows ``detail`` on the login page.
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


@router.get("/providers", response_model=OAuthProvidersResponse)
def list_oauth_providers():
    """The social login providers to show on the login page (public, no auth)."""
    return {"providers": [{"id": key, **meta} for key, meta in _PROVIDERS.items()]}


@router.post("/{provider}/start", response_model=OAuthStartResponse)
async def start(provider: str, request: Request, _rate_limit: RateLimitDep) -> OAuthStartResponse:
    url, state = await oauth_flow.authorization_url(
        _client(provider), get_redis(), SCOPE, provider, _redirect_uri(request, provider)
    )
    return OAuthStartResponse(authorization_url=url, state=state)


@router.post("/{provider}/finish", response_model=OAuthLoginResponse)
async def finish(
    provider: str, body: OAuthFinishRequest, request: Request, _rate_limit: RateLimitDep
):
    """Exchange the callback's code, find or create the user, sign them in.

    Also opens the server-side session (``user_id``) that token refresh and
    logout rely on, tenant SSO sessions included; the front forwards its cookie.
    """
    client = _client(provider)
    flow = oauth_flow.redeem_state(get_redis(), SCOPE, body.state, provider)
    if flow is None:
        raise _refused("OAuth session expired. Please try again.")
    try:
        email, name, subject = await oauth_flow.identity(
            client, provider, body.code, flow, _redirect_uri(request, provider)
        )
    except (AuthlibBaseError, httpx.HTTPError, KeyError, ValueError) as error:
        logger.warning("oauth.exchange_failed", provider=provider, error=type(error).__name__)
        raise _refused("Authentication failed. Please try again.") from error
    if not email:
        logger.warning("oauth.email_missing", provider=provider)
        raise _refused("Email address not provided. Please try again.")

    try:
        user_id, login = await oauth_login.sign_in(
            email, name, provider, subject, request.app.state.secret_key, get_client_ip(request)
        )
    except Exception as error:
        if is_database_connection_error(error):
            logger.error("oauth.database_connection_error", provider=provider)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Service temporarily unavailable. Please try again.",
            ) from error
        raise

    request.session.clear()
    request.session["user_id"] = user_id
    request.session["oauth_provider"] = provider
    return {**login, "jwt": login.pop("data", None)}
