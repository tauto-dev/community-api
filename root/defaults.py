"""
Default role configurations for new namespaces.

These roles are provisioned automatically when a namespace is created:
- ``admin``: Full access to all resources. Assigned to the namespace creator.
             When SSO is enabled, map your Keycloak admin role to this role via role_map.
- ``user``:  Standard read/write access. Suitable for regular team members.
             When SSO is enabled, map your Keycloak user role to this role via role_map.

Permission flags: r=read, w=write, d=delete
Resource list matches TENANT_RESOURCE_TYPES + ROOT_RESOURCE_TYPES in shared/permissions.py.
"""

from typing import Any

ADMIN_ROLE: dict[str, Any] = {
    "name": "admin",
    "description": "Administrator with full access to all resources",
    "endpoints": {
        # Tenant resources
        "projects": "rwd",
        "credentials": "rwd",
        "hosts": "rwd",
        "inventories": "rwd",
        "plays": "rwd",
        "runs": "rwd",
        "roles": "rwd",
        "namespace_users": "rwd",
        "connected-networks": "rwd",
        "notifications": "rwd",
        "workflows": "rwd",
        "approvals": "rwd",
        "statistics": "rwd",
        "sso": "rwd",
        "cluster": "rwd",
        "topology": "rwd",
        "security": "rwd",
        "billing": "rwd",
        # Root resources
        "namespace": "rwd",
    },
}

USER_ROLE: dict[str, Any] = {
    "name": "user",
    "description": "Standard user with read/write access to operational resources",
    "endpoints": {
        "projects": "rw",
        "credentials": "rw",
        "hosts": "rw",
        "inventories": "rw",
        "plays": "rw",
        "runs": "rw",
        "workflows": "rw",
        "statistics": "r",
        "versions": "r",
        "topology": "r",
    },
}
