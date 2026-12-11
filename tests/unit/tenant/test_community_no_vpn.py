"""Community has no connected networks: no routes, a clear 422, never a sidecar."""

from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from tenant.schemas.plays import PlayForm
from tenant.services import inventory_source_service, play_service, vpn_hook
from tenant.services.playbook_runner import PlaybookRunner
from tenant.services.run_preflight import PreflightError, run_preflight

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _no_installed_backend(monkeypatch):
    """A cloud test earlier in the process may have installed the SaaS backend."""
    monkeypatch.setattr(vpn_hook, "_backend", None)


def test_no_backend_in_community(community):
    assert vpn_hook.backend() is None
    assert vpn_hook.default_adapter() is None
    assert vpn_hook.reserve_network("ns", "job-1", SimpleNamespace(type="wireguard")) is None
    assert PlaybookRunner()._vpn_adapter is None


def test_play_cannot_reference_a_network(community):
    with pytest.raises(HTTPException) as exc:
        play_service._require_networks(PlayForm(connected_network="corp"))
    assert exc.value.status_code == 422
    assert exc.value.detail == vpn_hook.UNAVAILABLE
    play_service._require_networks(PlayForm())  # no network: fine


def test_inventory_source_cannot_reference_a_network(community):
    with pytest.raises(HTTPException) as exc:
        inventory_source_service._network(None, "corp")
    assert exc.value.status_code == 422
    assert inventory_source_service._network(None, None) is None


def test_run_of_a_play_with_a_stored_network_is_refused_not_given_a_sidecar(community):
    inventory = SimpleNamespace(
        name="prod",
        hosts=[
            SimpleNamespace(
                name="web-1", ip="10.0.0.1", hostname="", environment="", credential=None
            )
        ],
    )
    play = SimpleNamespace(inventory=inventory, connected_network=SimpleNamespace(name="corp"))

    with pytest.raises(PreflightError) as exc:
        run_preflight(play, "ns", Fernet.generate_key(), "job-1", vpn_adapter=None)

    assert exc.value.status_code == 422
    assert vpn_hook.UNAVAILABLE in exc.value.message
