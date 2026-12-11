"""Inventory groups, written as YAML in Ansible's own group syntax.

    web:
      hosts: [web-1, web-2]      # Tauto host names, all in this inventory
      vars:
        http_port: 80
      children: [canary]         # other groups defined here
    canary:
      hosts: [web-1]

``hosts`` and ``children`` also accept the Ansible mapping form
(``hosts: {web-1: }``) so YAML pasted from an existing inventory works, as long
as it carries no per-host vars: those belong on the host itself.
"""

import re
from typing import Any

import yaml
from fastapi import HTTPException, status

_GROUP_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_RESERVED = {"all", "ungrouped"}
_KEYS = {"hosts", "vars", "children"}

Groups = dict[str, dict[str, Any]]


def _names(value: Any, what: str, group: str) -> list[str]:
    """A list of names, or a mapping whose values are all empty."""
    if value is None:
        return []
    if isinstance(value, list):
        names = value
    elif isinstance(value, dict):
        if any(v not in (None, {}) for v in value.values()):
            raise ValueError(
                f"Group '{group}': {what} must be a list of names; set host variables "
                "on the host itself"
            )
        names = list(value)
    else:
        raise ValueError(f"Group '{group}': {what} must be a list of names")
    if not all(isinstance(n, str) and n for n in names):
        raise ValueError(f"Group '{group}': {what} must be a list of names")
    return names


def _check_no_cycle(groups: Groups) -> None:
    done: set[str] = set()

    def visit(name: str, path: list[str]) -> None:
        if name in path:
            cycle = " -> ".join([*path[path.index(name) :], name])
            raise ValueError(f"Groups contain each other in a loop: {cycle}")
        if name in done:
            return
        for child in groups[name]["children"]:
            visit(child, [*path, name])
        done.add(name)

    for name in groups:
        visit(name, [])


def parse_inventory_groups(raw: str | None, host_names: list[str]) -> Groups:
    """Return ``{group: {"hosts": [...], "vars": {...}, "children": [...]}}``.

    Raises ValueError with a message meant for the user when the YAML is not
    valid groups, names a host outside *host_names*, or nests groups in a loop.
    """
    if not raw or not raw.strip():
        return {}
    try:
        parsed = yaml.safe_load(raw)
    except yaml.YAMLError as e:
        raise ValueError(f"Groups are not valid YAML: {e}") from e
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise ValueError("Groups must be a YAML mapping of group name: settings")

    known_hosts = set(host_names)
    groups: Groups = {}
    for name, spec in parsed.items():
        name = str(name)
        if not _GROUP_NAME.fullmatch(name) or name in _RESERVED:
            raise ValueError(
                f"Invalid group name '{name}': use letters, digits and underscores, "
                "not starting with a digit, and not 'all' or 'ungrouped'"
            )
        spec = spec or {}
        if not isinstance(spec, dict) or set(spec) - _KEYS:
            raise ValueError(f"Group '{name}' may only set hosts, vars and children")
        hosts = _names(spec.get("hosts"), "hosts", name)
        unknown = [h for h in hosts if h not in known_hosts]
        if unknown:
            raise ValueError(
                f"Group '{name}' lists hosts that are not in this inventory: {', '.join(unknown)}"
            )
        group_vars = spec.get("vars") or {}
        if not isinstance(group_vars, dict):
            raise ValueError(f"Group '{name}': vars must be a mapping of name: value")
        groups[name] = {
            "hosts": hosts,
            "vars": {str(k): v for k, v in group_vars.items()},
            "children": _names(spec.get("children"), "children", name),
        }

    for name, group in groups.items():
        missing = [c for c in group["children"] if c not in groups]
        if missing:
            raise ValueError(
                f"Group '{name}' has children that are not defined: {', '.join(missing)}"
            )
    _check_no_cycle(groups)
    return groups


def require_inventory_groups(raw: str | None, host_names: list[str]) -> str:
    """Return *raw* unchanged, or raise a 422 telling the user what is wrong."""
    try:
        parse_inventory_groups(raw, host_names)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    return raw or ""
