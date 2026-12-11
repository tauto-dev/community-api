from types import SimpleNamespace

import pytest
import yaml
from fastapi import HTTPException

from tenant.services.inventory_groups import parse_inventory_groups, require_inventory_groups
from tenant.services.inventory_rendering import InventoryRenderError, build_inventory_artifacts

pytestmark = pytest.mark.unit

GROUPS = """
web:
  hosts: [web-1, web-2]
  vars:
    http_port: 80
  children: [canary]
canary:
  hosts:
    web-1:
db:
"""


def _host(id, name, ip):
    return SimpleNamespace(id=id, name=name, ip=ip, hostname="", environment="", credential=None)


def test_parse_normalizes_lists_and_ansible_mapping_form():
    groups = parse_inventory_groups(GROUPS, ["web-1", "web-2"])

    assert groups == {
        "web": {"hosts": ["web-1", "web-2"], "vars": {"http_port": 80}, "children": ["canary"]},
        "canary": {"hosts": ["web-1"], "vars": {}, "children": []},
        "db": {"hosts": [], "vars": {}, "children": []},
    }


@pytest.mark.parametrize("raw", [None, "", "# no groups yet\n"])
def test_empty_groups(raw):
    assert parse_inventory_groups(raw, []) == {}


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("- web", "mapping"),
        ("web: {hosts: [ghost]}", "not in this inventory: ghost"),
        ("web: {children: [nope]}", "not defined: nope"),
        ("a: {children: [b]}\nb: {children: [a]}", "loop: a -> b -> a"),
        ("all: {}", "Invalid group name 'all'"),
        ("web-servers: {}", "Invalid group name"),
        ("web: {host: [web-1]}", "only set hosts, vars and children"),
        ("web: {hosts: {web-1: {port: 22}}}", "on the host itself"),
        ("web: {vars: [1]}", "vars must be a mapping"),
        ("web: [bar", "not valid YAML"),
    ],
)
def test_invalid_groups_are_rejected_with_a_clear_message(raw, message):
    with pytest.raises(ValueError, match=message):
        parse_inventory_groups(raw, ["web-1"])
    with pytest.raises(HTTPException) as exc_info:
        require_inventory_groups(raw, ["web-1"])
    assert exc_info.value.status_code == 422


def test_groups_render_as_ansible_children_keyed_by_host_address():
    inventory = SimpleNamespace(
        name="inv-1",
        environment="",
        groups=GROUPS,
        hosts=[_host(1, "web-1", "10.0.0.1"), _host(2, "web-2", "10.0.0.2")],
    )

    rendered = yaml.safe_load(build_inventory_artifacts(inventory, None).json)

    assert rendered["all"]["children"] == {
        "web": {
            "hosts": {"10.0.0.1": {}, "10.0.0.2": {}},
            "vars": {"http_port": 80},
            "children": {"canary": {}},
        },
        "canary": {"hosts": {"10.0.0.1": {}}},
        "db": {},
    }


def test_run_fails_clearly_when_a_grouped_host_left_the_inventory():
    inventory = SimpleNamespace(
        name="inv-1",
        environment="",
        groups="web: {hosts: [web-1, old-name]}",
        hosts=[_host(1, "web-1", "10.0.0.1")],
    )

    with pytest.raises(InventoryRenderError, match="invalid groups.*old-name"):
        build_inventory_artifacts(inventory, None)
