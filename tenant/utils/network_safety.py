"""Network safety helpers for tenant-controlled outbound targets.

These checks reduce abuse risk where users can configure hosts or test external
cluster endpoints from the API process.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

from fastapi import HTTPException, status

from shared.web.outbound import assert_public_url


def _is_forbidden_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    # ::ffff:127.0.0.1 reaches 127.0.0.1. Older Python 3.12 patch releases
    # judge it on the IPv6 address alone (not loopback), so check the embedded
    # IPv4 address explicitly instead of relying on the interpreter version.
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_loopback or addr.is_multicast or addr.is_unspecified or addr.is_link_local


def _canonical_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
    # RFC 5952 dotted form for IPv4-mapped addresses on every Python version
    # (str() switched from ::ffff:cb00:7105 to ::ffff:203.0.113.5 mid-3.12).
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return f"::ffff:{addr.ipv4_mapped}"
    return str(addr)


def validate_runtime_target(value: str) -> str:
    """Validate host target used in inventory/runtime execution.

    Default policy blocks loopback/link-local/multicast/unspecified and private
    address ranges unless explicitly enabled with env flags.
    """
    candidate = (value or "").strip()
    if not candidate:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Host target is required",
        )

    lower = candidate.lower()
    blocked_hostnames = {"localhost", "localhost.localdomain"}
    if lower in blocked_hostnames:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Loopback host targets are not allowed",
        )

    try:
        parsed_ip = ipaddress.ip_address(candidate)
    except ValueError:
        return candidate

    if _is_forbidden_ip(parsed_ip):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This host target is blocked by security policy",
        )

    return _canonical_ip(parsed_ip)


_INTERNAL_K8S_HOSTNAMES = {
    "kubernetes",
    "kubernetes.default",
    "kubernetes.default.svc",
    "kubernetes.default.svc.cluster.local",
}


def _is_cluster_internal_service_hostname(hostname: str) -> bool:
    """True for DNS names that only resolve to a service inside a cluster.

    Covers the well-known in-cluster API server names plus any `*.svc` /
    `*.svc.cluster.local` name, which always refers to a Service in whatever
    cluster the resolving process runs in — never a legitimate external
    "customer" cluster host.
    """
    lower = hostname.lower().rstrip(".")
    if lower in _INTERNAL_K8S_HOSTNAMES:
        return True
    return lower.endswith(".svc") or lower.endswith(".svc.cluster.local")


def validate_k8s_cluster_host(host: str) -> str:
    """Validate a Kubernetes API endpoint host URL.

    Security-by-design policy:
    - must use HTTPS
    - must not contain URL-embedded credentials
    - localhost / loopback / link-local / multicast / unspecified targets are blocked
    - cluster-internal service DNS names (e.g. kubernetes.default.svc) are blocked,
      so a tenant cannot point their "customer" cluster at Tauto's own in-cluster
      API server or any other in-cluster service
    """
    candidate = (host or "").strip()
    if not candidate:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cluster host is required",
        )

    parsed = urlparse(candidate)
    if parsed.scheme != "https" or not parsed.netloc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cluster host must be a valid https:// URL",
        )
    if parsed.username or parsed.password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cluster host must not contain credentials",
        )

    hostname = parsed.hostname or ""
    if not hostname:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cluster host is invalid",
        )

    try:
        parsed_ip = ipaddress.ip_address(hostname)
    except ValueError:
        parsed_ip = None

    if hostname.lower() in {"localhost", "localhost.localdomain"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cluster host cannot target localhost",
        )

    if _is_cluster_internal_service_hostname(hostname):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cluster host cannot target an internal Kubernetes service DNS name",
        )

    if parsed_ip is not None and _is_forbidden_ip(parsed_ip):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cluster host is blocked by security policy",
        )

    # The API itself connects to this host: outside development it must
    # resolve to public addresses only, never to a private or internal one.
    return assert_public_url(candidate, "Cluster host")
