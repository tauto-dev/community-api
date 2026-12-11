"""OAuth 2.1 authorization server for MCP clients (Claude Code, Cursor, ...).

Plugs into the MCP SDK's auth routes (``/authorize``, ``/token``, ``/register``,
``/revoke``, metadata). Storage:

- Registered clients: ``oauth_clients`` (root DB, encrypted).
- Pending authorize requests and authorization codes: Redis with short TTLs,
  so any replica can finish a flow another replica started.
- Grants: one ``APIToken`` row per connection. The OAuth access token *is* a
  regular ``tauto_`` API token, so tenant auth, RBAC and the token page's
  revoke button work unchanged. Refresh rotates both secrets on that row.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import cast
from urllib.parse import urlparse

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from sqlalchemy import CursorResult, or_, update

from root.services.api_token_issue import generate_token
from shared.cache.client import get_redis
from shared.database import ROOT_DB_NAME, session_scope
from shared.models.APIToken import APIToken
from shared.models.OAuthClient import OAuthClient
from shared.observability.logging import get_logger
from shared.security.tokens import hash_token
from shared.web.http import frontend_url

logger = get_logger(__name__)

REQUEST_TTL_SECONDS = 600
CODE_TTL_SECONDS = 60
ACCESS_TOKEN_TTL_SECONDS = 3600
# A grant ends this long after the login that created it, however often it is
# refreshed: the user consents again rather than a leaked refresh token living
# forever.
GRANT_MAX_AGE = timedelta(days=int(os.getenv("MCP_GRANT_MAX_AGE_DAYS", "30")))
_REQUEST_KEY = "mcp_oauth:request:{}"
_CODE_KEY = "mcp_oauth:code:{}"


class GrantCode(AuthorizationCode):
    """Authorization code carrying what the user approved on the consent page."""

    user_id: int
    namespace_id: int
    permissions: dict[str, list[str]]
    client_name: str


def _consent_url(request_id: str) -> str:
    frontend = frontend_url()
    return f"{frontend}/authentication/mcp/consent?request={request_id}"


def _new_secret_pair() -> tuple[str, str]:
    return generate_token(), f"tauto_rt_{secrets.token_urlsafe(32)}"


_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _allowed_redirect(uri: str) -> bool:
    """https anywhere, or http to a loopback port (a desktop client, RFC 8252).

    Anyone can register a client, so this is what keeps a registered client
    from sending the user's authorization code to a plain-http host.
    """
    parsed = urlparse(uri)
    if parsed.scheme == "https" and parsed.hostname:
        return True
    return parsed.scheme == "http" and (parsed.hostname or "") in _LOOPBACK


def _grant_expired(row: APIToken) -> bool:
    created = row.createdAt
    if created.tzinfo is None:  # sqlite returns naive UTC
        created = created.replace(tzinfo=UTC)
    return created <= datetime.now(UTC) - GRANT_MAX_AGE


def _expires_at() -> datetime:
    return datetime.now(UTC) + timedelta(seconds=ACCESS_TOKEN_TTL_SECONDS)


# ── Consent-side helpers (called by root/routes/v1/mcp_oauth.py) ──


def _redis_get(key: str, *, delete: bool = False) -> bytes | str | None:
    """GET (or GETDEL) on the sync client; redis-py types it as maybe-awaitable."""
    redis = get_redis()
    return cast("bytes | str | None", redis.getdel(key) if delete else redis.get(key))


def load_pending_request(request_id: str) -> dict | None:
    raw = _redis_get(_REQUEST_KEY.format(request_id))
    return json.loads(raw) if raw else None


def complete_request(
    request_id: str,
    *,
    user_id: int | None = None,
    namespace_id: int | None = None,
    permissions: dict[str, list[str]] | None = None,
) -> str | None:
    """Consume a pending request; return the client redirect URL.

    With ``user_id`` an authorization code is issued, otherwise the user
    denied. Returns None if the request expired or was already used.
    """
    raw = _redis_get(_REQUEST_KEY.format(request_id), delete=True)
    if not raw:
        return None
    pending = json.loads(raw)

    if user_id is None:
        return construct_redirect_uri(
            pending["redirect_uri"], error="access_denied", state=pending["state"]
        )
    if namespace_id is None:
        raise ValueError("An approved MCP login needs a namespace")

    code = secrets.token_urlsafe(32)
    grant = GrantCode(
        code=code,
        scopes=pending["scopes"] or [],
        expires_at=time.time() + CODE_TTL_SECONDS,
        client_id=pending["client_id"],
        code_challenge=pending["code_challenge"],
        redirect_uri=pending["redirect_uri"],
        redirect_uri_provided_explicitly=pending["redirect_uri_provided_explicitly"],
        resource=pending["resource"],
        subject=str(user_id),
        user_id=user_id,
        namespace_id=namespace_id,
        permissions=permissions or {},
        client_name=pending["client_name"],
    )
    get_redis().setex(_CODE_KEY.format(code), CODE_TTL_SECONDS, grant.model_dump_json())
    logger.info("mcp_oauth.code_issued", client_id=grant.client_id, user_id=user_id)
    return construct_redirect_uri(pending["redirect_uri"], code=code, state=pending["state"])


# ── SDK provider ──────────────────────────────────────────────────


class McpOAuthProvider(OAuthAuthorizationServerProvider[GrantCode, RefreshToken, AccessToken]):
    """``OAuthAuthorizationServerProvider`` backed by the root DB and Redis."""

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        def _load() -> OAuthClientInformationFull | None:
            with session_scope(ROOT_DB_NAME) as db:
                row = db.query(OAuthClient).filter_by(client_id=client_id).first()
                return OAuthClientInformationFull.model_validate(row.info) if row else None

        return await asyncio.to_thread(_load)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        for uri in client_info.redirect_uris or []:
            if not _allowed_redirect(str(uri)):
                raise RegistrationError(
                    error="invalid_redirect_uri",
                    error_description="redirect_uris must be https, or http on a loopback address",
                )

        def _save() -> None:
            with session_scope(ROOT_DB_NAME) as db:
                row = OAuthClient(
                    client_id=client_info.client_id or "",
                    client_name=(client_info.client_name or "MCP client")[:255],
                )
                row.info = client_info.model_dump(mode="json", exclude_none=True)
                db.add(row)
                db.commit()

        await asyncio.to_thread(_save)
        logger.info("mcp_oauth.client_registered", client_id=client_info.client_id)

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        request_id = secrets.token_urlsafe(24)
        pending = {
            "client_id": client.client_id,
            "client_name": client.client_name or "MCP client",
            "redirect_uri": str(params.redirect_uri),
            "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
            "code_challenge": params.code_challenge,
            "state": params.state,
            "scopes": params.scopes,
            "resource": params.resource,
        }
        await asyncio.to_thread(
            get_redis().setex,
            _REQUEST_KEY.format(request_id),
            REQUEST_TTL_SECONDS,
            json.dumps(pending),
        )
        return _consent_url(request_id)

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> GrantCode | None:
        raw = await asyncio.to_thread(_redis_get, _CODE_KEY.format(authorization_code))
        if not raw:
            return None
        grant = GrantCode.model_validate_json(raw)
        return grant if grant.client_id == client.client_id else None

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: GrantCode
    ) -> OAuthToken:
        # GETDEL makes the code single-use even when two exchanges race.
        consumed = await asyncio.to_thread(
            get_redis().getdel, _CODE_KEY.format(authorization_code.code)
        )
        if not consumed:
            raise TokenError(error="invalid_grant", error_description="code already used")

        access, refresh = _new_secret_pair()
        grant = authorization_code

        def _create() -> None:
            with session_scope(ROOT_DB_NAME) as db:
                db.add(
                    APIToken(
                        user_id=grant.user_id,
                        namespace_id=grant.namespace_id,
                        name=f"MCP: {grant.client_name}"[:128],
                        token_hash=hash_token(access),
                        token_last_chars=access[-8:],
                        description="Created by an MCP client login",
                        permissions=grant.permissions,
                        is_active=True,
                        expires_at=_expires_at(),
                        oauth_client_id=client.client_id,
                        refresh_token_hash=hash_token(refresh),
                    )
                )
                db.commit()

        await asyncio.to_thread(_create)
        logger.info("mcp_oauth.grant_created", client_id=client.client_id, user_id=grant.user_id)
        return OAuthToken(
            access_token=access, expires_in=ACCESS_TOKEN_TTL_SECONDS, refresh_token=refresh
        )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        row = await asyncio.to_thread(_find_grant, APIToken.refresh_token_hash, refresh_token)
        if not row or row.oauth_client_id != client.client_id or _grant_expired(row):
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=client.client_id or "",
            scopes=[],
            subject=str(row.user_id),
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        access, refresh = _new_secret_pair()

        def _rotate() -> int:
            # Conditional UPDATE: of two concurrent refreshes with the same
            # token only one matches; the other gets invalid_grant.
            with session_scope(ROOT_DB_NAME) as db:
                result = db.execute(
                    update(APIToken)
                    .where(
                        APIToken.refresh_token_hash == hash_token(refresh_token.token),
                        APIToken.oauth_client_id == client.client_id,
                        APIToken.is_active.is_(True),
                        APIToken.createdAt > datetime.now(UTC) - GRANT_MAX_AGE,
                    )
                    .values(
                        token_hash=hash_token(access),
                        token_last_chars=access[-8:],
                        refresh_token_hash=hash_token(refresh),
                        expires_at=_expires_at(),
                    )
                )
                db.commit()
                return cast(CursorResult, result).rowcount

        if await asyncio.to_thread(_rotate) != 1:
            raise TokenError(error="invalid_grant", error_description="refresh token revoked")
        logger.info("mcp_oauth.token_refreshed", client_id=client.client_id)
        return OAuthToken(
            access_token=access, expires_in=ACCESS_TOKEN_TTL_SECONDS, refresh_token=refresh
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        row = await asyncio.to_thread(_find_grant, APIToken.token_hash, token)
        if not row:
            return None
        return AccessToken(
            token=token, client_id=row.oauth_client_id or "", scopes=[], subject=str(row.user_id)
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        token_hash = hash_token(token.token)

        def _revoke() -> None:
            with session_scope(ROOT_DB_NAME) as db:
                db.execute(
                    update(APIToken)
                    .where(
                        or_(
                            APIToken.token_hash == token_hash,
                            APIToken.refresh_token_hash == token_hash,
                        ),
                        APIToken.oauth_client_id.is_not(None),
                    )
                    .values(is_active=False)
                )
                db.commit()

        await asyncio.to_thread(_revoke)
        logger.info("mcp_oauth.token_revoked", client_id=token.client_id)


def _find_grant(column, value: str) -> APIToken | None:
    """Active OAuth-issued APIToken whose *column* hash matches *value*."""
    with session_scope(ROOT_DB_NAME) as db:
        return (
            db.query(APIToken)
            .filter(
                column == hash_token(value),
                APIToken.oauth_client_id.is_not(None),
                APIToken.is_active.is_(True),
            )
            .first()
        )
