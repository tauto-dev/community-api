"""
Tenant Models Package

These models are isolated per namespace/tenant database.
Each tenant has its own database with these tables.
"""

from shared.models.KubernetesCluster import TenantKubernetesCluster
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from tenant.models.AuditEvent import AuditEvent
from tenant.models.base import Base
from tenant.models.ConnectedNetwork import ConnectedNetwork
from tenant.models.Credential import Credential, CredentialInputSource
from tenant.models.Host import Host
from tenant.models.HostFact import HostFact
from tenant.models.HostFactHistory import HostFactHistory
from tenant.models.InboundWebhook import InboundWebhook, WebhookDelivery
from tenant.models.Inventory import Inventory
from tenant.models.InventorySource import InventorySource
from tenant.models.NotificationTarget import NotificationTarget
from tenant.models.Play import Play
from tenant.models.Project import Project
from tenant.models.ResourceVersion import (
    ConnectedNetworkVersion,
    CredentialVersion,
    HostVersion,
    InventoryVersion,
    PlayVersion,
    ProjectVersion,
)
from tenant.models.Run import Run
from tenant.models.RunHostResult import RunHostResult
from tenant.models.RunLogChunk import RunLogChunk
from tenant.models.RunResourceSnapshot import RunResourceSnapshot
from tenant.models.Schedule import Schedule
from tenant.models.Workflow import Workflow, WorkflowNodeRun, WorkflowRun


def get_all_models():
    """Import and return all model classes. Used for migrations."""
    return {
        "Role": Role,
        "AuditEvent": AuditEvent,
        "NamespaceUser": NamespaceUser,
        "ConnectedNetwork": ConnectedNetwork,
        "Credential": Credential,
        "Host": Host,
        "HostFact": HostFact,
        "HostFactHistory": HostFactHistory,
        "Inventory": Inventory,
        "InventorySource": InventorySource,
        "NotificationTarget": NotificationTarget,
        "Project": Project,
        "Play": Play,
        "Run": Run,
        "RunLogChunk": RunLogChunk,
        "TenantKubernetesCluster": TenantKubernetesCluster,
        "ConnectedNetworkVersion": ConnectedNetworkVersion,
        "CredentialVersion": CredentialVersion,
        "HostVersion": HostVersion,
        "InventoryVersion": InventoryVersion,
        "PlayVersion": PlayVersion,
        "ProjectVersion": ProjectVersion,
        "RunHostResult": RunHostResult,
        "RunResourceSnapshot": RunResourceSnapshot,
        "Schedule": Schedule,
        "CredentialInputSource": CredentialInputSource,
        "Workflow": Workflow,
        "InboundWebhook": InboundWebhook,
        "WebhookDelivery": WebhookDelivery,
        "WorkflowRun": WorkflowRun,
        "WorkflowNodeRun": WorkflowNodeRun,
    }


__all__ = [
    "Base",
    "get_all_models",
    "Role",
    "AuditEvent",
    "NamespaceUser",
    "ConnectedNetwork",
    "Credential",
    "Host",
    "HostFact",
    "HostFactHistory",
    "Inventory",
    "InventorySource",
    "NotificationTarget",
    "Project",
    "Play",
    "Run",
    "RunLogChunk",
    "TenantKubernetesCluster",
    "ConnectedNetworkVersion",
    "CredentialVersion",
    "HostVersion",
    "InventoryVersion",
    "PlayVersion",
    "ProjectVersion",
    "RunHostResult",
    "RunResourceSnapshot",
    "Schedule",
    "CredentialInputSource",
    "Workflow",
    "InboundWebhook",
    "WebhookDelivery",
    "WorkflowRun",
    "WorkflowNodeRun",
]
