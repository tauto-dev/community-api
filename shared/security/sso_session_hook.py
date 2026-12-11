"""Seam for the SaaS-only IdP renewal of an SSO session at token refresh.

The cloud edition installs an implementation (``root.cloud.sso_session``); a
community export has none, and its users never hold an SSO login.
"""

from typing import Protocol


class SsoSessionHook(Protocol):
    async def refresh(self, user, namespace: str, connection_id: int) -> None:
        """Renew the user's IdP session; raise HTTPException(401) to deny the refresh."""


_hook: SsoSessionHook | None = None


def install(hook: SsoSessionHook) -> None:
    global _hook
    _hook = hook


def get() -> SsoSessionHook | None:
    return _hook
