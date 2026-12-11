"""
Root API Models Package

These models exist ONLY in the root/tauto database.
No foreign keys to tenant databases - relationships are logical only.
"""

"""
Root models package initializer. Exposes Base and lazily imports models.
"""
from root.models.AdminAuditEvent import AdminAuditEvent
from root.models.base import Base
from root.models.Invitation import Invitation
from root.models.Kpi import KpiNamespaceDaily, KpiPlatformDaily, KpiRollupSchedule
from root.models.PendingDatabaseDrop import PendingDatabaseDrop
from shared.models.APIToken import APIToken
from shared.models.Namespace import Namespace
from shared.models.User import User, user_namespaces
from shared.models.UserActivityDaily import UserActivityDaily


def import_models():
    return {
        "User": User,
        "user_namespaces": user_namespaces,
        "Namespace": Namespace,
        "Invitation": Invitation,
        "APIToken": APIToken,
        "AdminAuditEvent": AdminAuditEvent,
        "UserActivityDaily": UserActivityDaily,
        "KpiNamespaceDaily": KpiNamespaceDaily,
        "KpiPlatformDaily": KpiPlatformDaily,
        "KpiRollupSchedule": KpiRollupSchedule,
        "PendingDatabaseDrop": PendingDatabaseDrop,
    }


__all__ = ["Base", "import_models"]
