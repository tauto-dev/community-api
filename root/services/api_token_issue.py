"""API token issuance shared by the token routes and the MCP OAuth provider."""

from __future__ import annotations

import secrets

from root.services.permissions_catalog import HIDDEN_PERMISSIONS
from root.services.token_permissions import (
    get_namespace_token_permissions,
    validate_requested_permissions,
)
from shared.models.Namespace import Namespace
from shared.models.User import User


def generate_token() -> str:
    """Generate a secure API token. Format: tauto_{random_32_chars}"""
    return f"tauto_{secrets.token_urlsafe(32)}"


def resolve_token_permissions(
    user: User, namespace: Namespace, requested: dict
) -> dict[str, list[str]]:
    """Validate *requested* against what *user* may delegate in *namespace*.

    Raises PermissionError on escalation, ValueError when nothing is granted.
    """
    available = {
        resource: actions
        for resource, actions in get_namespace_token_permissions(user, namespace).items()
        if resource not in HIDDEN_PERMISSIONS
    }
    validated = validate_requested_permissions(requested, available) if requested else {}
    if not validated:
        raise ValueError(
            "Permissions are required. Please select at least one resource with actions."
        )
    return validated
