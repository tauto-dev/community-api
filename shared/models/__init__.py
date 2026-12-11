"""
Shared Models Package

Models that are used by both root and tenant APIs.
This avoids cross-imports between root/ and tenant/.

Root DB models (RootBase):
- User, Namespace, APIToken

Tenant DB models (TenantBase):
- NamespaceUser, Role
"""

from shared.models.APIToken import APIToken
from shared.models.bases import RootBase, TenantBase
from shared.models.KubernetesCluster import TenantKubernetesCluster
from shared.models.Namespace import Namespace
from shared.models.NamespaceUser import NamespaceUser, namespace_users_roles
from shared.models.OAuthClient import OAuthClient
from shared.models.Role import Role
from shared.models.ScimSeat import ScimSeat
from shared.models.SSOConnection import SSOConnection
from shared.models.SSOIdentity import SSOIdentity
from shared.models.User import User, user_namespaces
from shared.models.UserActivityDaily import UserActivityDaily
from shared.models.UserTOTP import UserTOTP

__all__ = [
    "RootBase",
    "TenantBase",
    "User",
    "user_namespaces",
    "Namespace",
    "APIToken",
    "OAuthClient",
    "NamespaceUser",
    "namespace_users_roles",
    "Role",
    "SSOConnection",
    "SSOIdentity",
    "ScimSeat",
    "TenantKubernetesCluster",
    "UserTOTP",
    "UserActivityDaily",
]
