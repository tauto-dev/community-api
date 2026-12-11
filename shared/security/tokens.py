"""
Shared API-token helpers.

Centralizes the hashing scheme used for API tokens so the Root API (token
issuance/lookup) and Tenant API (token authentication) agree on a single
canonical representation.
"""

import hashlib


def hash_token(token: str) -> str:
    """Hash an API token value using SHA-256 and return its hex digest."""
    return hashlib.sha256(token.encode()).hexdigest()
