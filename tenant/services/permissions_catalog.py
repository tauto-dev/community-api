"""
Central permission/resource catalog for Tenant API role matrices.
"""

from shared.security.permissions import ROLE_RESOURCE_TYPES


def get_role_blueprint_types() -> list[str]:
    """Get resource types available for role endpoint matrices."""
    return list(ROLE_RESOURCE_TYPES)
