"""Settings every API shares: secrets, signing keys and the deployment mode.

One class, read from the environment, so each name and default is written
once and a deployment missing a secret fails at startup rather than on the
first request that needs it. App-specific knobs (billing prices, sweep
intervals...) stay with their services and go through ``shared.env``.
"""

from __future__ import annotations

from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

from shared.env import PLACEHOLDER_SECRET

TokenRole = Literal["sign", "verify", "none"]


def weak_secret(value: str) -> bool:
    """Too short, the shipped default, or barely varied (e.g. "aaaa...")."""
    return len(value) < 32 or value == PLACEHOLDER_SECRET or len(set(value)) < 8


class CoreSettings(BaseSettings):
    # Environment only; names are the field names in upper case.
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    secret_key: str = PLACEHOLDER_SECRET
    internal_shared_secret: str = ""
    fernet_secret_key: str = ""
    jwt_public_key: str = ""
    jwt_private_key: str = ""
    deployment_env: str = ""

    @property
    def is_development(self) -> bool:
        """Opt-in: unset is *not* development (see shared.env.is_development)."""
        return self.deployment_env.strip().lower() == "development"

    def problems(self, tokens: TokenRole, *, fernet: bool = True) -> list[str]:
        """What makes this configuration unsafe outside development.

        *tokens* is the app's part in user tokens: the root API signs them,
        the tenant and billing APIs verify them, the admin API uses neither.
        *fernet*: the app encrypts secrets at rest.
        """
        found = []
        # A guessable key lets anyone mint tokens or reach internal routes.
        if weak_secret(self.internal_shared_secret):
            found.append("INTERNAL_SHARED_SECRET is weak or unset")
        if tokens != "none":
            if weak_secret(self.secret_key):
                found.append("SECRET_KEY is weak or unset")
            if not self.jwt_public_key:
                found.append("JWT_PUBLIC_KEY is unset")
        if tokens == "sign" and not self.jwt_private_key:
            found.append("JWT_PRIVATE_KEY is unset")
        if tokens != "sign" and self.jwt_private_key:
            # Only the root API may hold the signing key: a leak elsewhere
            # must not let anyone mint tokens.
            found.append("JWT_PRIVATE_KEY must only be given to the root API")
        if fernet and not self.fernet_secret_key:
            found.append("FERNET_SECRET_KEY is unset")
        return found
