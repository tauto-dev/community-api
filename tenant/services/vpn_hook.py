"""Hook for connected networks (VPN sidecars), a SaaS-only feature.

The community edition has no connected networks: ``backend()`` is None there,
so the job builder never adds a sidecar and anything that references a network
fails with ``UNAVAILABLE``. The SaaS ``tenant.cloud`` package installs the real
backend (``tenant.cloud.services.vpn.backend``) from its ``register()``.
"""

from __future__ import annotations

from typing import Any, Protocol

from shared.cloud_loader import load_cloud
from shared.env import is_community

UNAVAILABLE = "Connected networks are not available in the community edition."


class VpnBackend(Protocol):
    def default_adapter(self) -> Any: ...

    def build_attachment(self, network: Any, job_name: str, adapter: Any) -> Any: ...

    def reserve_network(self, namespace: str, job_name: str, network: Any) -> int | None: ...

    def cleanup_ephemeral(
        self, network_type: str, token: str, config: dict, job_name: str
    ) -> None: ...


_backend: VpnBackend | None = None


def install(backend: VpnBackend | None) -> None:
    global _backend
    _backend = backend


def backend() -> VpnBackend | None:
    """The installed backend; cloud installs it on first use when ``register()`` has not run."""
    if _backend is None and not is_community() and (cloud := load_cloud("tenant.cloud")):
        cloud.install_vpn()
    return _backend


def default_adapter() -> Any:
    return b.default_adapter() if (b := backend()) else None


def reserve_network(namespace: str, job_name: str, network: Any) -> int | None:
    """Claim a one-run-at-a-time network; None when there is none to claim."""
    if network is None or (b := backend()) is None:
        return None
    return b.reserve_network(namespace, job_name, network)
