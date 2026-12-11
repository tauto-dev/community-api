"""Inventory rendering utilities.

Keeps representation logic out of ORM models by using dedicated dataclass DTOs.

The inventory is rendered as JSON (read by Ansible's built-in ``yaml``
inventory plugin), so variables keep their YAML types: strings with spaces,
lists and dicts all reach the playbook as written.

Ansible variable precedence (lowest → highest):
  1. Inventory group vars  → ``all.vars`` from inventory.environment
  2. Host vars             → per-host vars from host.environment
  3. Play extra vars       → ``-e @env/env.yml`` from play.environment

Host lines use the host's address (IP, else hostname) as the inventory alias
so task output (``ok: [100.76.224.28]``) names the real target instead of a
possibly misleading resource name like ``localhost``. ``ansible_host`` and
``ansible_connection=ssh`` are still set explicitly so an alias that happens
to be ``localhost`` is never special-cased by Ansible into a local connection.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from cryptography.fernet import InvalidToken

from shared.observability.logging import get_logger
from tenant.services.credential_secrets import secret_value
from tenant.services.inventory_groups import Groups, parse_inventory_groups
from tenant.services.inventory_snapshot import (
    Snapshot,
    SnapshotError,
    merge_snapshot,
    parse_snapshot,
)
from tenant.services.known_hosts import KNOWN_HOSTS_FILE
from tenant.services.vars_yaml import parse_vars_yaml

logger = get_logger(__name__)

# Where per-run SSH private keys are mounted inside the runner container.
SSH_KEY_MOUNT_DIR = "/home/ansible/ssh-keys"

# Decrypt callable: ciphertext → plaintext. Raises InvalidToken on key mismatch.
DecryptFn = Callable[[str], str]


class HostCredentialError(Exception):
    """Raised when a host credential secret cannot be decrypted."""


class InventoryRenderError(ValueError):
    """Raised when an inventory cannot be rendered into a usable Ansible source."""


def _parse_yaml_env(raw: str) -> dict[str, Any]:
    """Parse a host/inventory YAML environment, keeping native types.

    Lenient: rows saved before save-time validation may hold bad YAML; those
    are skipped with a warning instead of failing the run.
    """
    try:
        return parse_vars_yaml(raw)
    except ValueError:
        logger.warning("inventory.invalid_environment_yaml")
        return {}


def _decrypt_host_secret(
    credential, field_name: str, decrypt: DecryptFn | None, host_name: str
) -> str:
    """One credential field in plaintext (stored, or from its secret store).

    Key mismatches become a rich error; a store that fails raises
    SecretLookupError, which preflight turns into a 502.
    """
    if decrypt is None:
        return getattr(credential, field_name, "") or ""
    try:
        return secret_value(credential, field_name, decrypt)
    except InvalidToken as e:
        raise HostCredentialError(
            f"Credential '{getattr(credential, 'name', '?')}' for host '{host_name}' cannot be "
            "decrypted. It may have been encrypted with a different FERNET_SECRET_KEY; "
            "re-save the credential."
        ) from e


@dataclass(frozen=True, slots=True)
class HostConnectionVars:
    """Connection parameters and environment for one host in an Ansible inventory."""

    alias: str
    ansible_host: str
    ansible_user: str
    ansible_password: str
    ansible_become_password: str
    ssh_key_id: str = ""
    ssh_private_key: str = ""
    host_vars: dict[str, Any] = field(default_factory=dict)
    # The Tauto host name, which inventory groups refer to.
    name: str = ""

    @classmethod
    def from_host(cls, host, decrypt: DecryptFn | None = None):
        credential = host.credential
        name = (getattr(host, "name", "") or "").strip()
        address = (host.ip or host.hostname or "").strip()
        host_name = name or address or "?"
        key = _decrypt_host_secret(credential, "key", decrypt, host_name) if credential else ""
        return cls(
            # Address first: Ansible prints the alias in all task output, and a
            # resource name like "localhost" reads as the wrong target.
            alias=address or name,
            ansible_host=address,
            ansible_user=(getattr(credential, "username", "") or "") if credential else "",
            ansible_password=(
                _decrypt_host_secret(credential, "password", decrypt, host_name)
                if credential
                else ""
            ),
            ansible_become_password=(
                _decrypt_host_secret(credential, "root_password", decrypt, host_name)
                if credential
                else ""
            ),
            ssh_key_id=f"host-{getattr(host, 'id', 'x')}.key" if key else "",
            ssh_private_key=key,
            host_vars=_parse_yaml_env(getattr(host, "environment", "") or ""),
            name=name,
        )

    def connection_vars(self) -> dict[str, Any]:
        """Ordered connection vars; empty values are omitted entirely.

        ``ansible_connection=ssh`` is always set so a host aliased ``localhost``
        is never silently switched to a local connection by Ansible.
        Explicit host vars keep the last word (dict update order).
        """
        conn_vars: dict[str, Any] = {
            "ansible_host": self.ansible_host,
            "ansible_connection": "ssh",
        }
        if self.ansible_user:
            conn_vars["ansible_user"] = self.ansible_user
        if self.ansible_password:
            conn_vars["ansible_password"] = self.ansible_password
        if self.ansible_become_password:
            conn_vars["ansible_become_password"] = self.ansible_become_password
        if self.ssh_key_id:
            conn_vars["ansible_ssh_private_key_file"] = f"{SSH_KEY_MOUNT_DIR}/{self.ssh_key_id}"
        conn_vars.update(self.host_vars)
        return conn_vars

    def to_inventory_host(self) -> dict:
        return {self.alias: self.connection_vars()}


@dataclass(slots=True)
class InventoryPayload:
    """Inventory representation used by execution services."""

    hosts: list[HostConnectionVars] = field(default_factory=list)
    group_vars: dict[str, Any] = field(default_factory=dict)
    groups: Groups = field(default_factory=dict)

    @classmethod
    def from_inventory(cls, inventory, decrypt: DecryptFn | None = None, *, strict: bool = False):
        """Strict: invalid groups raise ValueError instead of being dropped."""
        hosts = [HostConnectionVars.from_host(host, decrypt) for host in inventory.hosts or []]
        group_vars = _parse_yaml_env(getattr(inventory, "environment", "") or "")
        raw_groups = getattr(inventory, "groups", "") or ""
        try:
            groups = parse_inventory_groups(raw_groups, [h.name for h in hosts])
        except ValueError:
            if strict:
                raise
            logger.warning("inventory.invalid_groups_yaml")
            groups = {}
        return cls(hosts=hosts, group_vars=group_vars, groups=groups)

    def to_json(self) -> str:
        # default=str: YAML dates/timestamps have no JSON form.
        return json.dumps(self.to_dict(), default=str)

    def to_dict(self) -> dict:
        payload: dict = {"all": {"hosts": {}}}
        for host in self.hosts:
            payload["all"]["hosts"].update(host.to_inventory_host())
        if self.group_vars:
            payload["all"]["vars"] = self.group_vars
        if self.groups:
            alias_by_name = {host.name: host.alias for host in self.hosts}
            children: dict = {}
            for name, group in self.groups.items():
                rendered: dict = {}
                if group["hosts"]:
                    rendered["hosts"] = {alias_by_name[h]: {} for h in group["hosts"]}
                if group["vars"]:
                    rendered["vars"] = group["vars"]
                if group["children"]:
                    rendered["children"] = {child: {} for child in group["children"]}
                children[name] = rendered
            payload["all"]["children"] = children
        return payload


@dataclass(frozen=True, slots=True)
class InventoryArtifacts:
    """Everything a run needs from an inventory: the JSON inventory and SSH key material."""

    json: str
    ssh_key_files: dict[str, str]  # {"host-<id>.key": "<decrypted PEM>"}
    # Tauto host name -> inventory alias, for names Ansible would not match.
    host_aliases: dict[str, str] = field(default_factory=dict)


def resolve_limit(limit: str, host_aliases: dict[str, str]) -> str:
    """Let ``--limit`` name hosts by their Tauto name as well as their address.

    Aliases are addresses (see the module docstring), so each comma-separated
    pattern that is a Tauto host name is swapped for that host's alias; every
    other pattern (an address, a group, a typo) is passed through for Ansible.
    """
    # ponytail: splits on "," only; Ansible's legacy ":" separator clashes with
    # IPv6 aliases. Parse ":" too if someone relies on it.
    if not limit or not host_aliases:
        return limit
    return ",".join(host_aliases.get(p.strip(), p.strip()) for p in limit.split(","))


def _synced_hosts(inventory, decrypt: DecryptFn | None) -> tuple[Snapshot, dict, dict[str, str]]:
    """The inventory source's last synced hosts, their connection vars and key file."""
    source = getattr(inventory, "source", None)
    if source is None:
        return Snapshot(), {}, {}
    try:
        snapshot = parse_snapshot(getattr(source, "snapshot", "") or "")
    except SnapshotError as e:
        raise InventoryRenderError(
            f"Inventory '{getattr(inventory, 'name', '?')}' has an unreadable synced "
            f"inventory ({e}); sync it again."
        ) from e
    credential = getattr(source, "host_credential", None)
    if not snapshot.hostvars or credential is None:
        return snapshot, {}, {}
    who = f"synced hosts of '{getattr(inventory, 'name', '?')}'"
    connection: dict[str, Any] = {}
    if credential.username:
        connection["ansible_user"] = credential.username
    if password := _decrypt_host_secret(credential, "password", decrypt, who):
        connection["ansible_password"] = password
    if become := _decrypt_host_secret(credential, "root_password", decrypt, who):
        connection["ansible_become_password"] = become
    key_files: dict[str, str] = {}
    if key := _decrypt_host_secret(credential, "key", decrypt, who):
        key_id = f"source-{getattr(source, 'id', 'x')}.key"
        key_files[key_id] = key
        connection["ansible_ssh_private_key_file"] = f"{SSH_KEY_MOUNT_DIR}/{key_id}"
    return snapshot, connection, key_files


def build_inventory_artifacts(inventory, decrypt: DecryptFn | None) -> InventoryArtifacts:
    """Render an inventory for execution: strict validation, decrypted secrets.

    Raises InventoryRenderError when the inventory cannot produce a usable
    Ansible source (no inventory, no hosts, or a host without an address) and
    HostCredentialError when a credential secret cannot be decrypted.
    """
    if not inventory:
        raise InventoryRenderError(
            "Play has no inventory bound. Refusing to run: Ansible would silently target the "
            "runner container's implicit localhost. Bind an inventory with at least one host."
        )
    try:
        payload = InventoryPayload.from_inventory(inventory, decrypt, strict=True)
    except ValueError as e:
        # Groups name hosts by Tauto name: renaming or removing a host after the
        # groups were saved lands here, with the message saying which one.
        raise InventoryRenderError(
            f"Inventory '{getattr(inventory, 'name', '?')}' has invalid groups: {e}"
        ) from e
    synced, synced_connection, synced_keys = _synced_hosts(inventory, decrypt)
    if not payload.hosts and not synced.hostvars:
        raise InventoryRenderError(
            f"Inventory '{getattr(inventory, 'name', '?')}' has no hosts. Refusing to run: "
            "Ansible would silently target the runner container's implicit localhost."
        )
    for host in payload.hosts:
        if not host.ansible_host:
            raise InventoryRenderError(
                f"Host '{host.alias or '?'}' in inventory "
                f"'{getattr(inventory, 'name', '?')}' has neither an IP nor a hostname."
            )
    ssh_key_files = {
        host.ssh_key_id: host.ssh_private_key for host in payload.hosts if host.ssh_key_id
    } | synced_keys
    known_hosts = getattr(inventory, "known_hosts", "") or ""
    if known_hosts:
        # Pinned keys: strict checking against them, for this inventory only.
        # Vars outrank the runner's ANSIBLE_HOST_KEY_CHECKING=False, so other
        # inventories keep trusting on first use. The file rides in the SSH key
        # secret (mounted read-only at SSH_KEY_MOUNT_DIR).
        ssh_key_files[KNOWN_HOSTS_FILE] = known_hosts
        pinned = f"-o UserKnownHostsFile={SSH_KEY_MOUNT_DIR}/{KNOWN_HOSTS_FILE}"
        extra = str(payload.group_vars.get("ansible_ssh_extra_args", "")).strip()
        payload.group_vars = {
            **payload.group_vars,
            "ansible_host_key_checking": True,
            "ansible_ssh_extra_args": f"{extra} {pinned}".strip(),
        }
    host_aliases = {
        host.name: host.alias
        for host in payload.hosts
        # A group of the same name keeps the name: Ansible matches it already.
        if host.name and host.name != host.alias and host.name not in payload.groups
    }
    rendered = payload.to_dict()
    merge_snapshot(rendered, synced, synced_connection)
    return InventoryArtifacts(
        json=json.dumps(rendered, default=str),
        ssh_key_files=ssh_key_files,
        host_aliases=host_aliases,
    )
