import pytest
from fastapi import HTTPException

from tenant.utils.network_safety import validate_k8s_cluster_host, validate_runtime_target

pytestmark = pytest.mark.unit


def test_validate_runtime_target_accepts_and_normalizes_ipv4():
    assert validate_runtime_target(" 203.0.113.5 ") == "203.0.113.5"


@pytest.mark.parametrize(
    "raw,normalized",
    [
        ("2001:db8::1", "2001:db8::1"),
        ("2001:0DB8:0000:0000:0000:0000:0000:0001", "2001:db8::1"),
        # IPv4-mapped: always the RFC 5952 dotted form, whatever the Python
        # patch release (3.12.3 prints ::ffff:cb00:7105, 3.12.13 the dotted one).
        ("::ffff:203.0.113.5", "::ffff:203.0.113.5"),
        ("::ffff:cb00:7105", "::ffff:203.0.113.5"),
    ],
)
def test_validate_runtime_target_accepts_and_normalizes_ipv6(raw, normalized):
    assert validate_runtime_target(raw) == normalized


@pytest.mark.parametrize(
    "blocked",
    [
        "::ffff:127.0.0.1",  # mapped loopback
        "::ffff:169.254.169.254",  # mapped link-local (cloud metadata)
        "::ffff:0.0.0.0",  # mapped unspecified
        "::ffff:224.0.0.1",  # mapped multicast
    ],
)
def test_validate_runtime_target_rejects_ipv4_mapped_unsafe(blocked):
    # Older Python 3.12 patch releases report these as safe on the IPv6
    # address itself, so the check must look at the embedded IPv4 address.
    with pytest.raises(HTTPException) as exc_info:
        validate_runtime_target(blocked)
    assert exc_info.value.status_code == 400


@pytest.mark.parametrize(
    "blocked",
    [
        "::1",  # loopback
        "::",  # unspecified
        "fe80::1",  # link-local
        "fe80::1%eth0",  # scoped link-local — ipaddress parses the zone id, still link-local
        "ff02::1",  # multicast
    ],
)
def test_validate_runtime_target_rejects_unsafe_ipv6(blocked):
    with pytest.raises(HTTPException) as exc_info:
        validate_runtime_target(blocked)
    assert exc_info.value.status_code == 400


def test_validate_runtime_target_passes_hostnames_through_untouched():
    assert validate_runtime_target("server.example.com") == "server.example.com"


def test_validate_k8s_cluster_host_accepts_a_normal_external_host():
    assert (
        validate_k8s_cluster_host("https://k8s.example.com:6443") == "https://k8s.example.com:6443"
    )


def test_validate_k8s_cluster_host_rejects_loopback_ip():
    with pytest.raises(HTTPException) as exc_info:
        validate_k8s_cluster_host("https://127.0.0.1:6443")

    assert exc_info.value.status_code == 400


def test_validate_k8s_cluster_host_rejects_localhost():
    with pytest.raises(HTTPException) as exc_info:
        validate_k8s_cluster_host("https://localhost:6443")

    assert exc_info.value.status_code == 400


@pytest.mark.parametrize(
    "hostname",
    [
        "kubernetes",
        "kubernetes.default",
        "kubernetes.default.svc",
        "kubernetes.default.svc.cluster.local",
        "some-other-service.some-namespace.svc",
        "some-other-service.some-namespace.svc.cluster.local",
    ],
)
def test_validate_k8s_cluster_host_rejects_cluster_internal_service_names(hostname):
    with pytest.raises(HTTPException) as exc_info:
        validate_k8s_cluster_host(f"https://{hostname}")

    assert exc_info.value.status_code == 400
    assert "internal Kubernetes service" in exc_info.value.detail


def test_validate_k8s_cluster_host_rejects_credentials_in_url():
    with pytest.raises(HTTPException) as exc_info:
        validate_k8s_cluster_host("https://user:pass@k8s.example.com:6443")

    assert exc_info.value.status_code == 400


def test_validate_k8s_cluster_host_rejects_non_https_scheme():
    with pytest.raises(HTTPException) as exc_info:
        validate_k8s_cluster_host("http://k8s.example.com:6443")

    assert exc_info.value.status_code == 400
