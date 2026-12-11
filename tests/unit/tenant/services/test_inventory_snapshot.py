"""Synced inventory snapshots: parsing ``--list`` output and merging it into a run."""

import json
from types import SimpleNamespace

import pytest

from tenant.services.inventory_rendering import InventoryRenderError, build_inventory_artifacts
from tenant.services.inventory_snapshot import (
    MAX_SNAPSHOT_BYTES,
    SnapshotError,
    merge_snapshot,
    parse_snapshot,
)

pytestmark = pytest.mark.unit

LIST_OUTPUT = json.dumps(
    {
        "_meta": {"hostvars": {"i-1": {"ansible_host": "203.0.113.5", "region": "eu-west-3"}}},
        "all": {"children": ["ungrouped", "aws_ec2", "tag_web"]},
        "aws_ec2": {"hosts": ["i-1", "i-2"]},
        "tag_web": {"hosts": ["i-1"], "vars": {"role": "web"}},
        "ungrouped": {},
    }
)


def test_parse_collects_hostvars_and_groups():
    snapshot = parse_snapshot(LIST_OUTPUT)
    assert snapshot.hostvars == {
        "i-1": {"ansible_host": "203.0.113.5", "region": "eu-west-3"},
        "i-2": {},
    }
    assert snapshot.groups["tag_web"] == {"hosts": ["i-1"], "children": [], "vars": {"role": "web"}}
    assert snapshot.groups["all"]["children"] == ["aws_ec2", "tag_web"]


@pytest.mark.parametrize("raw", ["not json", "[1, 2]", '{"_meta": {"hostvars": []}}'])
def test_parse_refuses_malformed_output(raw):
    with pytest.raises(SnapshotError):
        parse_snapshot(raw)


def test_parse_refuses_oversized_output():
    with pytest.raises(SnapshotError, match="larger than"):
        parse_snapshot(" " * (MAX_SNAPSHOT_BYTES + 1))


def test_merge_keeps_static_hosts_and_plugin_vars_win():
    payload = {"all": {"hosts": {"10.0.0.1": {"ansible_host": "10.0.0.1"}}, "vars": {"x": 1}}}
    merge_snapshot(payload, parse_snapshot(LIST_OUTPUT), {"ansible_user": "ec2-user"})

    hosts = payload["all"]["hosts"]
    assert "10.0.0.1" in hosts
    assert hosts["i-1"] == {
        "ansible_connection": "ssh",
        "ansible_user": "ec2-user",
        "ansible_host": "203.0.113.5",
        "region": "eu-west-3",
    }
    assert payload["all"]["children"]["tag_web"] == {"hosts": {"i-1": {}}, "vars": {"role": "web"}}
    assert "ungrouped" not in payload["all"]["children"]
    assert payload["all"]["vars"] == {"x": 1}


def _inventory(snapshot: str, hosts=(), credential=None):
    source = SimpleNamespace(id=7, snapshot=snapshot, host_credential=credential)
    return SimpleNamespace(
        name="cloud", hosts=list(hosts), environment="", groups="", known_hosts="", source=source
    )


def test_inventory_with_only_synced_hosts_renders_with_the_host_credential_key():
    credential = SimpleNamespace(
        name="ssh", username="admin", password="", root_password="", key="PEM"
    )
    artifacts = build_inventory_artifacts(_inventory(LIST_OUTPUT, credential=credential), None)

    rendered = json.loads(artifacts.json)
    assert rendered["all"]["hosts"]["i-2"]["ansible_ssh_private_key_file"].endswith("/source-7.key")
    assert artifacts.ssh_key_files == {"source-7.key": "PEM"}


def test_inventory_without_static_or_synced_hosts_is_refused():
    with pytest.raises(InventoryRenderError, match="no hosts"):
        build_inventory_artifacts(_inventory(""), None)
