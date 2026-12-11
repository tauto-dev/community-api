"""
Security package — authentication, authorization, sessions, and SSO.

Aggregates the shared security primitives used by both Root and Tenant APIs:
JWT/2FA/OTP/TOTP token flows, CSRF protection, RBAC permission helpers,
server-side session handling, and OIDC/SSO runtime helpers.
"""

from shared.security.auth import (
    AuthConfig,
    configure_auth,
    decode_jwt_token,
    get_current_user,
    get_root_db_session,
    internal_auth_required,
    token_required,
    verify_internal_auth,
)
from shared.security.csrf import (
    CSRFMiddleware,
    get_csrf_token,
)
from shared.security.jwt import (
    blacklist_token,
    create_jwt_token,
    create_partial_jwt_token,
    get_jwt_expiration_minutes,
    is_token_blacklisted,
    verify_partial_jwt_token,
)
from shared.security.otp import (
    generate_otp,
    get_otp_cooldown_remaining,
    invalidate_otp,
    verify_otp,
)
from shared.security.permissions import (
    ACTION_TO_FLAG,
    PERMISSION_FLAGS_ORDER,
    filter_visible,
    has_required_permission,
    normalize_permission_value,
    normalize_role_endpoints,
)
from shared.security.sessions import (
    RedisSessionStore,
    check_session_health,
    get_session_middleware_config,
)
from shared.security.tokens import hash_token
from shared.security.totp import (
    generate_backup_codes,
    generate_totp_secret,
    get_provisioning_uri,
    get_qr_data_url,
    verify_backup_code,
    verify_totp_code,
)
from shared.security.two_factor import check_2fa_requirement

__all__ = [
    # auth
    "AuthConfig",
    "configure_auth",
    "decode_jwt_token",
    "get_current_user",
    "get_root_db_session",
    "internal_auth_required",
    "token_required",
    "verify_internal_auth",
    # csrf
    "CSRFMiddleware",
    "get_csrf_token",
    # jwt
    "blacklist_token",
    "create_jwt_token",
    "create_partial_jwt_token",
    "get_jwt_expiration_minutes",
    "is_token_blacklisted",
    "verify_partial_jwt_token",
    # otp
    "generate_otp",
    "get_otp_cooldown_remaining",
    "invalidate_otp",
    "verify_otp",
    # permissions
    "ACTION_TO_FLAG",
    "PERMISSION_FLAGS_ORDER",
    "filter_visible",
    "has_required_permission",
    "normalize_permission_value",
    "normalize_role_endpoints",
    # sessions
    "RedisSessionStore",
    "check_session_health",
    "get_session_middleware_config",
    # totp
    "generate_backup_codes",
    "generate_totp_secret",
    "get_provisioning_uri",
    "get_qr_data_url",
    "verify_backup_code",
    "verify_totp_code",
    # tokens
    "hash_token",
    # two-factor
    "check_2fa_requirement",
]
