"""Inventory sources: validation, create/replace, delete, and the synced hosts view.

One source per inventory. Its cloud credential must match the plugin, its
host credential must be an SSH one, and its YAML options may not pick another
plugin: ``plugin:`` is always written from the source's own field.
"""

from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from shared.observability.logging import get_logger
from tenant.models.ConnectedNetwork import ConnectedNetwork
from tenant.models.Credential import Credential, CredentialType
from tenant.models.Inventory import Inventory
from tenant.models.InventorySource import InventoryPlugin, InventorySource
from tenant.schemas.inventory_sources import InventorySourceIn
from tenant.services import vpn_hook
from tenant.services.inventory_snapshot import SnapshotError, parse_snapshot
from tenant.services.schedule_service import next_fire, validate_cron
from tenant.services.vars_yaml import parse_vars_yaml

logger = get_logger(__name__)

PLUGIN_CREDENTIAL: dict[InventoryPlugin, CredentialType] = {
    InventoryPlugin.AWS_EC2: CredentialType.AWS,
    InventoryPlugin.AZURE_RM: CredentialType.AZURE,
    InventoryPlugin.GCP_COMPUTE: CredentialType.GCP,
    InventoryPlugin.VMWARE_VM_INVENTORY: CredentialType.VMWARE,
}


def _unprocessable(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail)


def _inventory(db: Session, name: str) -> Inventory:
    inventory = db.query(Inventory).filter_by(name=name).first()
    if inventory is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Inventory not found")
    return inventory


def get_source(db: Session, inventory_name: str) -> InventorySource:
    source = _inventory(db, inventory_name).source
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Inventory has no source")
    return source


def _credential(db: Session, name: str | None, expected: CredentialType, role: str):
    if not name:
        return None
    credential = db.query(Credential).filter_by(name=name).first()
    if credential is None:
        raise _unprocessable(f"Credential '{name}' not found")
    if credential.type != expected:
        raise _unprocessable(f"The {role} must be a {expected.value} credential")
    return credential


def plugin_config(source: InventorySource) -> dict:
    """The plugin file's content: the saved options with ``plugin`` forced."""
    options = parse_vars_yaml(source.config)
    return {**options, "plugin": _plugin_fqcn(source.plugin)}


def _plugin_fqcn(plugin: InventoryPlugin) -> str:
    return {
        InventoryPlugin.AWS_EC2: "amazon.aws.aws_ec2",
        InventoryPlugin.AZURE_RM: "azure.azcollection.azure_rm",
        InventoryPlugin.GCP_COMPUTE: "google.cloud.gcp_compute",
        InventoryPlugin.VMWARE_VM_INVENTORY: "community.vmware.vmware_vm_inventory",
    }[plugin]


def _network(db: Session, name: str | None) -> ConnectedNetwork | None:
    """The source's VPN, if any (WireGuard, OpenVPN or Tailscale)."""
    if not name:
        return None
    if vpn_hook.backend() is None:
        raise _unprocessable(vpn_hook.UNAVAILABLE)
    network = db.query(ConnectedNetwork).filter_by(name=name).first()
    if network is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Connected network '{name}' not found"
        )
    return network


def put_source(db: Session, inventory_name: str, data: InventorySourceIn, user: str):
    inventory = _inventory(db, inventory_name)
    try:
        parse_vars_yaml(data.config)
        if data.cron:
            validate_cron(data.cron, data.timezone)
    except ValueError as e:
        raise _unprocessable(str(e)) from e
    credential = _credential(db, data.credential, PLUGIN_CREDENTIAL[data.plugin], "credential")
    host_credential = _credential(
        db, data.host_credential, CredentialType.SERVER, "host credential"
    )
    network = _network(db, data.connected_network)

    source = inventory.source
    if source is None:
        source = InventorySource(createdBy=user)
        inventory.source = source
    source.plugin = data.plugin
    source.config = data.config
    source.credential = credential
    source.host_credential = host_credential
    source.connected_network = network
    source.cron = data.cron
    source.timezone = data.timezone
    source.enabled = data.enabled
    # Re-armed from now on every save, like play schedules.
    source.next_sync_at = (
        next_fire(data.cron, data.timezone, datetime.now(UTC))
        if data.cron and data.enabled
        else None
    )
    source.updatedBy = user
    db.commit()
    logger.info(
        "inventory_source.saved", inventory=inventory_name, plugin=data.plugin.value, user=user
    )
    return source


def delete_source(db: Session, inventory_name: str) -> None:
    inventory = _inventory(db, inventory_name)
    if inventory.source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Inventory has no source")
    inventory.source = None
    db.commit()


def source_out(source: InventorySource) -> dict:
    return {
        "plugin": source.plugin,
        "config": source.config,
        "credential": source.credential.name if source.credential else None,
        "host_credential": source.host_credential.name if source.host_credential else None,
        "connected_network": source.connected_network.name if source.connected_network else None,
        "cron": source.cron,
        "timezone": source.timezone,
        "enabled": source.enabled,
        "next_sync_at": source.next_sync_at,
        "synced_at": source.synced_at,
        "host_count": source.host_count,
        "last_sync_run_name": source.last_sync_run_name,
        "last_error": source.last_error,
    }


def synced_hosts(source: InventorySource, offset: int, limit: int) -> tuple[list[dict], int]:
    """One page of the last synced hosts, by name, with their groups."""
    try:
        snapshot = parse_snapshot(source.snapshot or "")
    except SnapshotError:
        return [], 0
    groups_of: dict[str, list[str]] = {}
    for group, body in snapshot.groups.items():
        for host in body["hosts"]:
            groups_of.setdefault(host, []).append(group)
    names = sorted(snapshot.hostvars)
    page = [
        {"name": n, "groups": sorted(groups_of.get(n, [])), "vars": snapshot.hostvars[n]}
        for n in names[offset : offset + limit]
    ]
    return page, len(names)
