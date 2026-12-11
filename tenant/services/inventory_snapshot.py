"""Synced inventory snapshots: parse ``ansible-inventory --list`` and merge it into a run.

A sync stores the plugin's ``--list --export`` output as-is. That format is
the script-inventory one (top-level groups with ``hosts``/``children``/
``vars``, host vars under ``_meta.hostvars``), not the YAML-plugin one the
run pod reads, so it is converted here when a play's inventory is rendered.

Synced hosts keep their plugin-given inventory name as the alias, connect over
SSH with the source's host credential, and plugin host vars (``ansible_host``
from ``compose``, tags, regions...) keep the last word.
"""

import json
from dataclasses import dataclass, field
from typing import Any

# Larger outputs are refused at sync time instead of bloating every run Secret.
MAX_SNAPSHOT_BYTES = 20 * 1024 * 1024

_IMPLICIT_GROUPS = ("all", "ungrouped")


class SnapshotError(ValueError):
    """The sync output is not a usable ``ansible-inventory --list`` document."""


@dataclass(slots=True)
class Snapshot:
    hostvars: dict[str, dict[str, Any]] = field(default_factory=dict)
    # group -> {"hosts": [...], "children": [...], "vars": {...}}
    groups: dict[str, dict[str, Any]] = field(default_factory=dict)


def parse_snapshot(raw: str) -> Snapshot:
    """Parse ``--list`` output; ``SnapshotError`` on anything malformed."""
    if len(raw.encode()) > MAX_SNAPSHOT_BYTES:
        raise SnapshotError(f"Inventory is larger than {MAX_SNAPSHOT_BYTES // (1024 * 1024)} MB")
    if not raw.strip():
        return Snapshot()
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SnapshotError(f"Inventory output is not JSON: {exc.msg}") from exc
    if not isinstance(doc, dict):
        raise SnapshotError("Inventory output is not a JSON object")
    meta = doc.get("_meta")
    hostvars = meta.get("hostvars", {}) if isinstance(meta, dict) else {}
    if hostvars is None:
        hostvars = {}
    if not isinstance(hostvars, dict):
        raise SnapshotError("Inventory _meta.hostvars is not an object")
    snapshot = Snapshot(
        hostvars={str(h): v if isinstance(v, dict) else {} for h, v in hostvars.items()}
    )
    for name, group in doc.items():
        if name == "_meta" or not isinstance(group, dict):
            continue
        hosts = [str(h) for h in group.get("hosts") or []]
        for host in hosts:
            snapshot.hostvars.setdefault(host, {})
        group_vars = group.get("vars")
        snapshot.groups[str(name)] = {
            "hosts": hosts,
            "children": [str(c) for c in group.get("children") or [] if c not in _IMPLICIT_GROUPS],
            "vars": group_vars if isinstance(group_vars, dict) else {},
        }
    return snapshot


def merge_snapshot(payload: dict, snapshot: Snapshot, connection: dict[str, Any]) -> None:
    """Add *snapshot*'s hosts and groups to a rendered inventory *payload*, in place.

    *connection*: the vars every synced host gets (``ansible_user``,
    ``ansible_password``, key file...), below the plugin's own host vars.
    A group the static inventory also defines gets the union of both.
    """
    all_group = payload.setdefault("all", {})
    hosts = all_group.setdefault("hosts", {})
    for alias, host_vars in snapshot.hostvars.items():
        hosts[alias] = {"ansible_connection": "ssh", **connection, **host_vars}
    children = all_group.setdefault("children", {})
    for name, group in snapshot.groups.items():
        if name in _IMPLICIT_GROUPS:
            if name == "all" and group["vars"]:
                # Static inventory vars win over plugin-level ones.
                all_group["vars"] = {**group["vars"], **all_group.get("vars", {})}
            continue
        rendered = children.setdefault(name, {})
        if group["hosts"]:
            rendered.setdefault("hosts", {}).update({h: {} for h in group["hosts"]})
        if group["vars"]:
            rendered["vars"] = {**group["vars"], **rendered.get("vars", {})}
        if group["children"]:
            rendered.setdefault("children", {}).update({c: {} for c in group["children"]})
    if not children:
        all_group.pop("children")
