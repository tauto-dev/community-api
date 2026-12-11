"""Typed environment-variable parsing.

A single home for the ``os.getenv(...) .lower() in ("true", "1", "yes")`` idiom
that was copy-pasted across the codebase, plus numeric variants that fall back to
a default (and log) instead of raising on a malformed value — the behaviour a
service wants at startup.
"""

from __future__ import annotations

import os
from typing import Literal

# Shipped default for SECRET_KEY: fine in development, refused at startup
# anywhere else (shared.security.auth.configure_auth).
PLACEHOLDER_SECRET = "change-this-secret-key"


def _logger():
    # Imported when first needed: the logging module reads shared.env itself.
    from shared.observability.logging import get_logger

    return get_logger(__name__)


_TRUTHY = ("true", "1", "yes", "on")
_FALSY = ("false", "0", "no", "off")


def env_flag(name: str, *, default: bool = False, environ: dict[str, str] | None = None) -> bool:
    """Return the boolean value of *name*: ``true``/``1``/``yes``/``on`` or
    ``false``/``0``/``no``/``off``, any case. Unset, empty or anything else is
    *default*, logged when it was a typo: a misspelt "ture" must not flip a
    default-on sweep off, nor a default-off one on."""
    raw = (os.environ if environ is None else environ).get(name)
    if raw is None or raw.strip() == "":
        return default
    value = raw.strip().lower()
    if value in _TRUTHY:
        return True
    if value in _FALSY:
        return False
    _logger().warning("env.invalid_flag", name=name, value=raw, default=default)
    return default


def is_development() -> bool:
    """Whether this process is explicitly a development one.

    Opt-in: an unset ``DEPLOYMENT_ENV`` is *not* development. Development
    switches protections off (private outbound targets, weak-secret checks,
    non-secure cookies), so a deployment that forgot the variable must get the
    safe behaviour, not the convenient one.
    """
    return deployment_env() == "development"


def env_int(name: str, default: int, *, environ: dict[str, str] | None = None) -> int:
    """Return the int value of *name*, or *default* (logged) if unset/malformed."""
    raw = (os.environ if environ is None else environ).get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        _logger().warning("env.bad_value", name=name, value=raw, fallback=default)
        return default


def env_float(name: str, default: float, *, environ: dict[str, str] | None = None) -> float:
    """Return the float value of *name*, or *default* (logged) if unset/malformed."""
    raw = (os.environ if environ is None else environ).get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw.strip())
    except ValueError:
        _logger().warning("env.bad_value", name=name, value=raw, fallback=default)
        return default


def secret_key() -> str:
    """``SECRET_KEY``, read when called (tests and reloads see the current value)."""
    return os.getenv("SECRET_KEY", PLACEHOLDER_SECRET)


def deployment_env() -> str:
    """``DEPLOYMENT_ENV``, lower case; "" when unset."""
    return os.environ.get("DEPLOYMENT_ENV", "").strip().lower()


def deployment_label() -> str:
    """The environment name for logs, traces and error reports."""
    return deployment_env() or "development"


def fernet_secret_key() -> str:
    """``FERNET_SECRET_KEY`` (comma-separated, newest first), read when called."""
    return os.getenv("FERNET_SECRET_KEY", "")


def internal_shared_secret() -> str:
    """``INTERNAL_SHARED_SECRET``, read when called."""
    return os.getenv("INTERNAL_SHARED_SECRET", "")


def edition() -> Literal["cloud", "community"]:
    """``TAUTO_EDITION``: "cloud" (default) or "community". Anything else is refused."""
    value = os.environ.get("TAUTO_EDITION", "").strip().lower() or "cloud"
    if value not in ("cloud", "community"):
        raise RuntimeError(f"TAUTO_EDITION must be 'cloud' or 'community', got {value!r}")
    return value  # type: ignore[return-value]


def is_community() -> bool:
    return edition() == "community"


def community_namespace() -> str:
    """The single namespace a community install runs in (``COMMUNITY_NAMESPACE``)."""
    return os.environ.get("COMMUNITY_NAMESPACE", "").strip() or "community"


def configured_frontend_url() -> str:
    """``FRONTEND_URL`` without a trailing slash; "" when unset."""
    return os.environ.get("FRONTEND_URL", "").strip().rstrip("/")


def assert_edition_config() -> None:
    """Refuse to start a community install with SaaS-only features or no FRONTEND_URL."""
    if not is_community():
        return
    for flag in ("BILLING_ENABLED", "NAMESPACE_PURGE_ENABLED"):
        if env_flag(flag):
            raise RuntimeError(f"{flag} cannot be enabled when TAUTO_EDITION=community")
    if not configured_frontend_url():
        raise RuntimeError("FRONTEND_URL is required when TAUTO_EDITION=community")
    from shared.security.namespace_names import is_valid_namespace_name

    if not is_valid_namespace_name(community_namespace()):
        raise RuntimeError(
            f"COMMUNITY_NAMESPACE {community_namespace()!r} is reserved or invalid "
            "(lowercase letters and digits, 2-32 chars, not a platform name)"
        )
