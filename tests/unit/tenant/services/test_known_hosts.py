"""Pinned host keys: validated on save, and strict checking for that inventory's runs."""

import json
from types import SimpleNamespace

import pytest

from tenant.services.inventory_rendering import SSH_KEY_MOUNT_DIR, build_inventory_artifacts
from tenant.services.known_hosts import KNOWN_HOSTS_FILE, normalize_known_hosts

pytestmark = pytest.mark.unit

KEY = "AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
LINE = f"web.example.com ssh-ed25519 {KEY}"


def test_normalize_keeps_entries_and_drops_blanks_and_comments():
    text = f"# from ssh-keyscan\n\n  {LINE}  \n@cert-authority *.example.com ssh-ed25519 {KEY}\n"

    assert (
        normalize_known_hosts(text) == f"{LINE}\n@cert-authority *.example.com ssh-ed25519 {KEY}\n"
    )


@pytest.mark.parametrize(
    "bad",
    ["web.example.com", "web.example.com not-a-type AAAA", "web.example.com ssh-ed25519 !!!"],
)
def test_normalize_refuses_a_malformed_line(bad):
    with pytest.raises(ValueError, match="line 1"):
        normalize_known_hosts(bad)


def _inventory(known_hosts="", environment=""):
    host = SimpleNamespace(
        id=1, name="web", hostname="web.example.com", ip="", credential=None, environment=""
    )
    return SimpleNamespace(
        name="prod", hosts=[host], environment=environment, groups="", known_hosts=known_hosts
    )


def test_an_inventory_with_pinned_keys_runs_with_strict_checking():
    artifacts = build_inventory_artifacts(
        _inventory(f"{LINE}\n", environment="ansible_ssh_extra_args: -o Compression=yes"), None
    )

    variables = json.loads(artifacts.json)["all"]["vars"]
    assert variables["ansible_host_key_checking"] is True
    assert variables["ansible_ssh_extra_args"] == (
        f"-o Compression=yes -o UserKnownHostsFile={SSH_KEY_MOUNT_DIR}/{KNOWN_HOSTS_FILE}"
    )
    assert artifacts.ssh_key_files[KNOWN_HOSTS_FILE] == f"{LINE}\n"


def test_an_inventory_without_pinned_keys_is_unchanged():
    artifacts = build_inventory_artifacts(_inventory(), None)

    assert "vars" not in json.loads(artifacts.json)["all"]
    assert KNOWN_HOSTS_FILE not in artifacts.ssh_key_files
