"""Tests for rerun resolution.

The behaviour under test is the split described in
``tenant/services/rerun_resolver``: what a run *targeted* is replayed from its
snapshots, while what it *authenticates with* is read live.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from tenant.models.RunResourceSnapshot import RunResourceSnapshot
from tenant.services.rerun_resolver import resolve_rerun


def _row(resource_type, resource_name, snapshot, resource_id=1, revision=1, row_id=1):
    row = RunResourceSnapshot(
        run_id=10,
        resource_type=resource_type,
        resource_id=resource_id,
        resource_name=resource_name,
        revision=revision,
        snapshot=json.dumps(snapshot),
    )
    row.id = row_id
    return row


def _session(rows, get_map=None):
    """Session double: the snapshot query returns ``rows``; ``get`` uses a map."""
    session = MagicMock()
    session.query.return_value.filter_by.return_value.order_by.return_value.all.return_value = rows
    lookups = get_map or {}
    session.get.side_effect = lambda model, pk: lookups.get((model.__name__, pk))
    return session


def _credential(name="ssh-prod", cred_id=7, password="current-ciphertext"):  # nosemgrep: python.lang.security.audit.hardcoded-password-default-argument.hardcoded-password-default-argument -- test helper default; fake ciphertext string, not a real credential  # fmt: skip
    from tenant.models.Credential import Credential

    credential = Credential(name=name, username="deploy", password=password)
    credential.id = cred_id
    return credential


def _run():
    return SimpleNamespace(id=10, name="play-1-20260501-120000")


def _base_rows():
    """A minimal but complete provenance record: play + project + inventory + host."""
    return [
        _row("plays", "play-1", {"name": "play-1", "tags": "deploy", "forks": 9}, 1, 2, 1),
        _row(
            "projects",
            "proj-1",
            {"name": "proj-1", "url": "https://git/x.git", "branch": "v1", "path": "site.yml"},
            2,
            1,
            2,
        ),
        _row("inventories", "inv-1", {"name": "inv-1", "environment": "tier: web\n"}, 3, 3, 3),
        _row("hosts", "web-01", {"id": 12, "name": "web-01", "ip": "10.0.0.5"}, 12, 1, 4),
    ]


def test_pins_play_project_and_host_fields_from_snapshot():
    resolution = resolve_rerun(_session(_base_rows()), _run())

    play = resolution.exec_play
    assert play.tags == "deploy"
    assert play.forks == 9
    assert play.project.branch == "v1"
    assert play.project.url == "https://git/x.git"
    assert play.inventory.environment == "tier: web\n"
    # The host IP is replayed from the snapshot even though the live host row
    # is never consulted — this is the inventory-edited-after-the-run case.
    assert [h.ip for h in play.inventory.hosts] == ["10.0.0.5"]
    assert [h.id for h in play.inventory.hosts] == [12]


def test_new_snapshot_fields_flow_through_without_code_changes():
    """A column added to Play/Host later must reach the rerun automatically.

    `_snapshot_resource` captures every column, so the resolver must replay
    whatever it finds rather than a hardcoded list. Otherwise adding a Play
    field silently makes reruns fall back to the runner's defaults.
    """
    rows = _base_rows()
    rows[0] = _row(
        "plays",
        "play-1",
        {"name": "play-1", "tags": "deploy", "forks": 9, "future_option": "strategy=free"},
        1,
        2,
        1,
    )
    rows[3] = _row(
        "hosts",
        "web-01",
        {"id": 12, "name": "web-01", "ip": "10.0.0.5", "future_host_field": 2222},
        12,
        1,
        4,
    )

    resolution = resolve_rerun(_session(rows), _run())

    check_play = resolution.exec_play
    assert check_play.future_option == "strategy=free"
    assert check_play.inventory.hosts[0].future_host_field == 2222
    # Known fields still resolve, and defaults still fill genuine gaps.
    assert check_play.tags == "deploy"
    assert check_play.become is False


def test_relationship_names_are_replaced_by_objects():
    """Snapshots store relationships as names; execution needs real objects."""
    rows = _base_rows()
    # inventories snapshot records its hosts as a list of names.
    rows[2] = _row(
        "inventories",
        "inv-1",
        {"name": "inv-1", "environment": "", "hosts": ["web-01"]},
        3,
        3,
        3,
    )
    rows[0] = _row(
        "plays",
        "play-1",
        {"name": "play-1", "inventory": "inv-1", "project": "proj-1"},
        1,
        2,
        1,
    )

    play = resolve_rerun(_session(rows), _run()).exec_play

    # Not the string "inv-1" / "proj-1" that the snapshot recorded.
    assert not isinstance(play.inventory, str)
    assert not isinstance(play.project, str)
    assert play.inventory.name == "inv-1"
    # And inventory.hosts is host objects, not the recorded name list.
    assert [h.ip for h in play.inventory.hosts] == ["10.0.0.5"]


def test_credential_identity_is_pinned_but_value_is_live():
    rows = _base_rows()
    rows[3] = _row(
        "hosts", "web-01", {"id": 12, "name": "web-01", "ip": "10.0.0.5", "credential": "ssh-prod"}
    )
    rows.append(_row("credentials", "ssh-prod", {"name": "ssh-prod"}, resource_id=7, row_id=5))

    live = _credential(password="rotated-ciphertext")
    resolution = resolve_rerun(_session(rows, {("Credential", 7): live}), _run())

    # Resolved by the pinned resource_id, and carrying the CURRENT secret.
    host = resolution.exec_play.inventory.hosts[0]
    assert host.credential is live
    assert host.credential.password == "rotated-ciphertext"
    assert resolution.live_credentials == [live]


def test_deleted_pinned_credential_is_a_conflict():
    rows = _base_rows()
    rows[3] = _row(
        "hosts", "web-01", {"id": 12, "name": "web-01", "ip": "10.0.0.5", "credential": "ssh-prod"}
    )
    rows.append(_row("credentials", "ssh-prod", {"name": "ssh-prod"}, resource_id=7, row_id=5))

    # session.get returns None => the credential row is gone.
    with pytest.raises(HTTPException) as excinfo:
        resolve_rerun(_session(rows), _run())

    assert excinfo.value.status_code == 409
    assert "ssh-prod" in excinfo.value.detail


def test_connected_network_resolved_by_pinned_id():
    from tenant.models.ConnectedNetwork import ConnectedNetwork, ConnectedNetworkType

    network = ConnectedNetwork(name="net-1", type=ConnectedNetworkType.TAILSCALE, description="")
    network.id = 5
    rows = [*_base_rows(), _row("connected-networks", "net-1", {"name": "net-1"}, 5, 1, 6)]

    resolution = resolve_rerun(_session(rows, {("ConnectedNetwork", 5): network}), _run())

    assert resolution.exec_play.connected_network is network
    assert resolution.live_network is network


def test_deleted_connected_network_is_a_conflict():
    rows = [*_base_rows(), _row("connected-networks", "net-1", {"name": "net-1"}, 5, 1, 6)]

    with pytest.raises(HTTPException) as excinfo:
        resolve_rerun(_session(rows), _run())

    assert excinfo.value.status_code == 409
    assert "net-1" in excinfo.value.detail


def test_pinned_snapshots_exclude_live_value_resource_types():
    """Credentials/networks must not be copied forward at their old revision."""
    from tenant.models.ConnectedNetwork import ConnectedNetwork, ConnectedNetworkType

    rows = [
        *_base_rows(),
        _row("credentials", "ssh-prod", {"name": "ssh-prod"}, resource_id=7, row_id=5),
        _row("connected-networks", "net-1", {"name": "net-1"}, 5, 1, 6),
    ]
    network = ConnectedNetwork(name="net-1", type=ConnectedNetworkType.TAILSCALE, description="")
    network.id = 5

    resolution = resolve_rerun(
        _session(rows, {("Credential", 7): _credential(), ("ConnectedNetwork", 5): network}),
        _run(),
    )

    kinds = {row.resource_type for row in resolution.pinned_snapshots}
    assert kinds == {"plays", "projects", "inventories", "hosts"}


def test_run_without_provenance_is_a_conflict():
    with pytest.raises(HTTPException) as excinfo:
        resolve_rerun(_session([]), _run())

    assert excinfo.value.status_code == 409
    assert "no recorded resource provenance" in excinfo.value.detail


def test_run_missing_play_snapshot_is_a_conflict():
    rows = [_row("inventories", "inv-1", {"name": "inv-1"}, 3, 1, 1)]

    with pytest.raises(HTTPException) as excinfo:
        resolve_rerun(_session(rows), _run())

    assert excinfo.value.status_code == 409
    assert "missing the play configuration" in excinfo.value.detail


def _pinned_rows(run_on="customer"):
    rows = _base_rows()
    rows[0] = _row("plays", "play-1", {"name": "play-1", "run_on": run_on, "runner": "eu"}, 1, 2, 1)
    return rows


def test_pinned_runner_is_the_one_the_original_run_used():
    """The snapshot keeps the pin as a name; the run's runner_id survives renames."""
    run = SimpleNamespace(id=10, name="play-1-x", runner_id=4)

    assert resolve_rerun(_session(_pinned_rows()), run).exec_play.runner_id == 4


def test_pinned_runner_falls_back_to_its_name_when_the_original_never_scheduled():
    session = _session(_pinned_rows())
    session.query.return_value.filter_by.return_value.first.return_value = SimpleNamespace(id=6)
    run = SimpleNamespace(id=10, name="play-1-x", runner_id=None)

    assert resolve_rerun(session, run).exec_play.runner_id == 6


def test_deleted_pinned_runner_is_a_conflict():
    session = _session(_pinned_rows())
    session.query.return_value.filter_by.return_value.first.return_value = None
    run = SimpleNamespace(id=10, name="play-1-x", runner_id=None)

    with pytest.raises(HTTPException) as exc:
        resolve_rerun(session, run)

    assert exc.value.status_code == 409


def test_unpinned_play_reruns_unpinned():
    run = SimpleNamespace(id=10, name="play-1-x", runner_id=4)

    assert resolve_rerun(_session(_pinned_rows("auto")), run).exec_play.runner_id is None


@pytest.mark.parametrize(
    "play_snapshot",
    [
        {"name": "play-1", "vault_credentials": ["vault-prod"]},
        # Runs from before plays took several vault credentials.
        {"name": "play-1", "vault_credential": "vault-prod"},
    ],
)
def test_vault_credentials_are_pinned_by_identity_and_read_live(play_snapshot):
    rows = _base_rows()
    rows[0] = _row("plays", "play-1", play_snapshot)
    rows.append(_row("credentials", "vault-prod", {"name": "vault-prod"}, resource_id=8, row_id=6))

    live = _credential(name="vault-prod", cred_id=8, password="rotated-vault-ciphertext")
    resolution = resolve_rerun(_session(rows, {("Credential", 8): live}), _run())

    assert resolution.exec_play.vault_credentials == [live]
    assert live in resolution.live_credentials
