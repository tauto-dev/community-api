"""Tenant-configured URLs can't make the API call internal addresses."""

import httpx
import pytest

from shared.web import outbound
from shared.web.outbound import UnsafeTarget, check_public_url, public_transport, tls_verify

pytestmark = pytest.mark.unit


@pytest.fixture
def production(monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_ENV", "production")


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data/",  # cloud metadata
        "http://127.0.0.1:6379/",
        "http://10.0.0.5/realms/x",
        "http://100.64.0.1/",  # CGNAT
        "http://[::1]/",
        "http://localhost:8080/realms/x",
        "http://tenant:5001/",  # bare in-cluster service name
        "http://redis.default.svc.cluster.local/",
        "https://user:pw@8.8.8.8/",
        "file:///etc/passwd",
    ],
)
def test_internal_targets_are_refused(production, url):
    with pytest.raises(UnsafeTarget):
        check_public_url(url)


def test_public_address_is_allowed(production):
    check_public_url("https://8.8.8.8/realms/acme")


def test_development_allows_the_local_keycloak(monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_ENV", "development")

    check_public_url("http://localhost:8080/realms/acme")


def test_tls_checks_stay_on_outside_development(production, monkeypatch):
    monkeypatch.setenv("FLASK_DEBUG", "1")

    assert tls_verify() is True


async def test_the_connection_goes_to_the_address_that_was_checked(production, monkeypatch):
    """No second DNS lookup: a rebinding answer can't sneak in between check and connect."""
    answers = iter([[(2, 1, 6, "", ("8.8.8.8", 443))], [(2, 1, 6, "", ("10.0.0.5", 443))]])
    monkeypatch.setattr(outbound.socket, "getaddrinfo", lambda *a, **k: next(answers))
    dialled = []

    class Inner:
        async def connect_tcp(self, host, port, **_kw):
            dialled.append(host)
            raise ConnectionError("stop here")

    backend = outbound._PinnedBackend(Inner())
    with pytest.raises(ConnectionError):
        await backend.connect_tcp("idp.example.com", 443)

    assert dialled == ["8.8.8.8"]


async def test_a_host_resolving_to_an_internal_address_is_never_dialled(production, monkeypatch):
    monkeypatch.setattr(
        outbound.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("169.254.169.254", 80))]
    )
    transport = public_transport()

    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(UnsafeTarget):
            await client.get("http://metadata.attacker.example/token")


def test_both_http_libraries_keep_the_pinned_backend():
    import httpx2

    for module in (httpx, httpx2):
        backend = public_transport(module=module)._pool._network_backend
        assert isinstance(backend, outbound._PinnedBackend)
