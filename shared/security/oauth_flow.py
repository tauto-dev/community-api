"""Server-side OAuth 2.0 / OIDC authorization-code flow for a BFF front.

Shared by the root API (customer app sign-in) and the admin API (console
sign-in). The browser never talks to the API: the front's server asks
``start`` for the provider's authorization URL, sends the browser there, and
posts the callback's ``code`` and ``state`` to ``finish``. The flow's secrets
(PKCE verifier, OIDC nonce) stay here, in Redis behind a hashed state, single
use, for 10 minutes; the front binds the state to the browser (sealed cookie).

Tenant SSO (``tenant/cloud/sso``) is a separate flow and does not use this module.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, cast

from pydantic import BaseModel, Field

from shared.security import social_oauth
from shared.web.schemas import ResponseModel

STATE_TTL_SECONDS = 600


class OAuthStartResponse(ResponseModel):
    """Send the browser to ``authorization_url``; keep ``state`` to check the callback."""

    authorization_url: str
    state: str


class OAuthFinishRequest(BaseModel):
    code: str = Field(min_length=1, max_length=2048)
    state: str = Field(min_length=8, max_length=256)


def _state_key(scope: str, state: str) -> str:
    # Hashed, so a Redis dump holds no usable state.
    return f"{scope}:oauth:state:" + hashlib.sha256(state.encode()).hexdigest()


async def authorization_url(
    client: Any, redis: Any, scope: str, provider: str, redirect_uri: str
) -> tuple[str, str]:
    """``(url to send the browser to, state)``; the flow secrets go to Redis."""
    data = await client.create_authorization_url(redirect_uri)
    flow = {"provider": provider, **{k: data.get(k) for k in ("code_verifier", "nonce")}}
    redis.set(_state_key(scope, data["state"]), json.dumps(flow), ex=STATE_TTL_SECONDS)
    return data["url"], data["state"]


def redeem_state(redis: Any, scope: str, state: str, provider: str) -> dict | None:
    """The flow behind *state*, once (GETDEL); None if unknown, used, or another provider's."""
    raw = cast("bytes | str | None", redis.getdel(_state_key(scope, state)))
    flow = json.loads(raw) if raw else None
    return flow if flow and flow.get("provider") == provider else None


async def identity(
    client: Any, provider: str, code: str, flow: dict, redirect_uri: str
) -> tuple[str | None, str | None, str]:
    """Exchange *code* (PKCE) and return ``(verified email or None, name, subject)``."""
    token = await client.fetch_access_token(
        redirect_uri=redirect_uri, code=code, code_verifier=flow.get("code_verifier")
    )
    claims = None
    if provider != "github":
        claims = await client.parse_id_token(
            token, nonce=flow.get("nonce"), claims_options=social_oauth.claims_options(provider)
        )
    return await social_oauth.verified_identity(provider, client, token, claims)
