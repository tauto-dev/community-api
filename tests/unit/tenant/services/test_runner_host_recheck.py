"""A runner's host is re-checked on every connect: its DNS may have changed
since it was saved (DNS rebinding toward an internal service)."""

import socket
from types import SimpleNamespace

import pytest

from shared.web import outbound
from shared.web.outbound import UnsafeTarget
from tenant.services import kubernetes_config

pytestmark = pytest.mark.unit

RUNNER = SimpleNamespace(
    host="https://k8s.example.com:6443",
    ca_cert="",
    service_account_token="t",
    verify_ssl=True,
)


@pytest.fixture
def resolves_to(monkeypatch):
    monkeypatch.setattr(outbound, "private_targets_allowed", lambda: False)

    def set_address(address):
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 6443))],
        )

    return set_address


def test_refuses_a_host_that_now_resolves_to_a_private_address(resolves_to, monkeypatch):
    resolves_to("10.0.0.7")
    built = []
    monkeypatch.setattr(kubernetes_config, "_build_api_client", lambda **k: built.append(k))

    with pytest.raises(UnsafeTarget):
        kubernetes_config.client_for_runner(RUNNER)
    assert built == []


def test_connects_when_the_host_still_resolves_publicly(resolves_to, monkeypatch):
    resolves_to("93.184.216.34")
    monkeypatch.setattr(kubernetes_config, "_build_api_client", lambda **k: "client")

    assert kubernetes_config.client_for_runner(RUNNER) == "client"
