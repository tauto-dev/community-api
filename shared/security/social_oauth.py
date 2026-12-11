"""Social sign-in providers (Google, GitHub, Microsoft) shared by root and admin.

``specs()`` holds each provider's Authlib registration; ``verified_identity``
reads ``(email, name, sub)`` from a finished token exchange. Only an email the
provider vouches for is returned: both logins link accounts by email, so an
unverified one would hand over whichever account holds it.

No authlib import here (the billing image does not ship it): callers pass
their own Authlib client, used only for ``client.get(path, token=...)``.
"""

from __future__ import annotations

import os
from typing import Any

from shared.env import is_community

# Personal Microsoft accounts (outlook.com, hotmail...) all sign in from this
# tenant; Microsoft verifies their email itself.
MSA_TENANT_ID = "9188040d-6c67-4c5b-b112-36a304b66dad"
_MULTI_TENANT = ("common", "organizations", "consumers")


def microsoft_tenant() -> str:
    """``common`` (personal + work accounts) unless OAUTH_MICROSOFT_TENANT pins one."""
    return os.getenv("OAUTH_MICROSOFT_TENANT", "").strip() or "common"


def _oidc(metadata_url: str) -> dict:
    return {
        "server_metadata_url": metadata_url,
        # PKCE (S256) on top of the client secret.
        "client_kwargs": {"scope": "openid email profile", "code_challenge_method": "S256"},
    }


def specs() -> dict[str, tuple[str, dict]]:
    """``{id: (display name, authlib register kwargs)}``.

    Community has one provider, the instance's own OIDC IdP (and none until
    ``OAUTH_OIDC_METADATA_URL`` is set); the social ones are cloud only.
    """
    if is_community():
        url = os.getenv("OAUTH_OIDC_METADATA_URL", "").strip()
        name = os.getenv("OAUTH_OIDC_DISPLAY_NAME", "").strip() or "SSO"
        return {"oidc": (name, _oidc(url))} if url else {}
    return {
        "google": ("Google", _oidc("https://accounts.google.com/.well-known/openid-configuration")),
        "github": (
            "GitHub",
            {
                "access_token_url": "https://github.com/login/oauth/access_token",
                "authorize_url": "https://github.com/login/oauth/authorize",
                "api_base_url": "https://api.github.com/",
                "client_kwargs": {"scope": "user:email"},
            },
        ),
        "microsoft": (
            "Microsoft",
            _oidc(
                f"https://login.microsoftonline.com/{microsoft_tenant()}"
                "/v2.0/.well-known/openid-configuration"
            ),
        ),
    }


def credentials(provider: str, prefixes: tuple[str, ...] = ("OAUTH",)) -> tuple[str, str] | None:
    """``(client id, secret)`` from the first ``{prefix}_{PROVIDER}_CLIENT_*`` pair set."""
    key = provider.upper()
    for prefix in prefixes:
        client_id = os.getenv(f"{prefix}_{key}_CLIENT_ID", "").strip()
        secret = os.getenv(f"{prefix}_{key}_CLIENT_SECRET", "").strip()
        if client_id and secret:
            return client_id, secret
    return None


def _microsoft_issuer_ok(claims: Any, value: str) -> bool:
    return value == f"https://login.microsoftonline.com/{claims.get('tid')}/v2.0"


def claims_options(provider: str) -> dict | None:
    """Extra id_token checks for Authlib, or None for its defaults.

    Microsoft's multi-tenant metadata gives the issuer as the literal
    ``.../{tenantid}/v2.0``, so Authlib's default ``iss`` check always fails;
    the issuer must instead match the token's own tenant.
    """
    if provider == "microsoft" and microsoft_tenant() in _MULTI_TENANT:
        return {"iss": {"essential": True, "validate": _microsoft_issuer_ok}}
    return None


def _microsoft_email(claims: dict) -> str | None:
    # A work tenant's admin can set any ``email`` on a user (the nOAuth
    # takeover): trust it only from the personal-account tenant, or when
    # Entra says the tenant owns the domain (optional claim ``xms_edov``).
    trusted = claims.get("tid") == MSA_TENANT_ID or claims.get("xms_edov") in (True, "true", 1)
    return claims.get("email") if trusted else None


async def _github_identity(client: Any, token: dict) -> tuple[str | None, str | None, str]:
    user = (await client.get("user", token=token)).json()
    emails = (await client.get("user/emails", token=token)).json() or []
    verified = [e for e in emails if e.get("verified")]
    # The profile email if GitHub verified it, else the verified primary.
    match = next(
        (e for e in verified if user.get("email") and e.get("email") == user["email"]), None
    )
    match = match or next((e for e in verified if e.get("primary")), None)
    return (match or {}).get("email"), user.get("login"), str(user.get("id", ""))


async def verified_identity(
    provider: str, client: Any, token: dict, claims: dict | None = None
) -> tuple[str | None, str | None, str]:
    """``(verified email or None, display name, provider subject)``.

    *claims* are the parsed id_token claims; when omitted they are read from
    ``token["userinfo"]`` (set by Authlib's ``authorize_access_token``).
    """
    if provider == "github":
        return await _github_identity(client, token)
    if provider not in ("google", "microsoft", "oidc"):
        return None, None, ""

    found = claims or token.get("userinfo")
    if not found and provider == "google":
        found = (await client.get("userinfo", token=token)).json()
    info = dict(found or {})
    if provider in ("google", "oidc"):
        email = info.get("email") if info.get("email_verified") in (True, "true") else None
    else:
        email = _microsoft_email(info)
    name = info.get("name") or (email.split("@")[0] if email else None)
    return email, name, str(info.get("sub", ""))
