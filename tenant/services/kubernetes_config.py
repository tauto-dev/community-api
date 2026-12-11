"""
Kubernetes Client Factory

Provides `get_kubernetes_client_for_tenant(namespace)` that:
  1. Takes the tenant's oldest enabled external runner (TenantKubernetesCluster).
     New runs never come through here — they are scheduled by
     runner_scheduling.reserve_runner; this serves rows with no recorded runner.
  2. If found → builds a kubernetes.client.ApiClient from stored credentials.
  3. If not found and Tauto itself runs inside the target cluster (the base
     app cluster) → builds a client from the kubelet-projected service
     account token/CA, which Kubernetes rotates automatically.
  4. If not found and running outside the cluster → builds a client from the
     static K8S_DEFAULT_* env-var cluster (no automatic rotation; intended
     for local/dev setups where Tauto doesn't run in-cluster).

Replaces all legacy `config.load_kube_config()` calls.

Authentication method: Service Account Bearer Token + CA Certificate.
"""

import base64
import os
import tempfile

from kubernetes import client, config
from kubernetes.config.config_exception import ConfigException

from shared.models.KubernetesCluster import TenantKubernetesCluster
from shared.observability.logging import get_logger
from shared.web.outbound import check_public_url
from tenant.services.runner_lookup import enabled_runners

logger = get_logger(__name__)


# ── Default cluster: in-cluster (auto-rotated) or env vars ───────
# These are used when a tenant has no custom cluster configured.


def _load_in_cluster_config() -> client.Configuration | None:
    """Return a Configuration built from the kubelet-projected service account.

    Only succeeds when the process is actually running inside a Kubernetes
    pod (the base app cluster). The token/CA come from files kubelet keeps
    rotated in place, and the returned Configuration's `refresh_api_key_hook`
    re-reads the token file automatically — no app-level rotation logic
    needed. Returns None outside a cluster so callers fall back to the
    static env-var cluster.
    """
    configuration = client.Configuration()
    try:
        config.load_incluster_config(configuration)
    except ConfigException:
        return None
    return configuration


def _get_default_host() -> str:
    return os.getenv("K8S_DEFAULT_HOST", "")


def _get_default_ca_cert() -> str:
    return os.getenv("K8S_DEFAULT_CA_CERT", "")


def _get_default_sa_token() -> str:
    return os.getenv("K8S_DEFAULT_SA_TOKEN", "")


def _get_default_verify_ssl() -> bool:
    return os.getenv("K8S_DEFAULT_VERIFY_SSL", "true").lower() in ("true", "1", "yes")


def _write_ca_cert_to_tempfile(ca_cert_b64: str) -> str:
    """Decode a base64-encoded CA cert and write it to a temp file.

    Returns the path to the temporary file.
    The caller is responsible for cleanup, but for long-running processes
    the file is kept alive for the duration of the client's use.
    """
    ca_bytes = base64.b64decode(ca_cert_b64)
    with tempfile.NamedTemporaryFile(delete=False, suffix=".crt", prefix="tauto-k8s-ca-") as tmp:
        tmp.write(ca_bytes)
        tmp.flush()
        return tmp.name


# Default timeouts for test/health-check requests (seconds).
_TEST_CONNECT_TIMEOUT = 5


_TEST_READ_TIMEOUT = 10


def _build_api_client(
    host: str,
    ca_cert_b64: str,
    sa_token: str,
    verify_ssl: bool = True,
    *,
    connect_timeout: int | None = None,
    read_timeout: int | None = None,
    retries: int | None = None,
) -> client.ApiClient:
    """Build a kubernetes ApiClient using bearer token + CA cert auth.

    Args:
        host: Kubernetes API server URL (e.g. https://api-server:6443).
        ca_cert_b64: Base64-encoded CA certificate.
        sa_token: Service account bearer token.
        verify_ssl: Whether to verify SSL certificates.
        connect_timeout: Optional socket connect timeout (seconds).
        read_timeout: Optional socket read timeout (seconds).
        retries: Override urllib3 retry count (``0`` disables retries).

    Returns:
        A configured kubernetes.client.ApiClient.
    """
    configuration = client.Configuration()
    configuration.host = host
    configuration.verify_ssl = verify_ssl
    configuration.api_key = {"authorization": f"Bearer {sa_token}"}

    # Connection / read timeouts for health-checks & test requests.
    if connect_timeout is not None or read_timeout is not None:
        configuration.retries = retries if retries is not None else 1

    if verify_ssl and ca_cert_b64:
        ca_cert_path = _write_ca_cert_to_tempfile(ca_cert_b64)
        configuration.ssl_ca_cert = ca_cert_path
    elif not verify_ssl:
        import urllib3

        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    api_client = client.ApiClient(configuration)
    return api_client


def client_for_runner(runner: TenantKubernetesCluster) -> client.ApiClient:
    """ApiClient for an external runner's stored credentials.

    The host was checked when saved, but its DNS can change since (rebinding):
    re-check it on every connect. Raises ``UnsafeTarget`` (a ValueError).
    ponytail: the Kubernetes client resolves the name again when it dials, so
    a resolver flipping between the two lookups still slips through; pinning
    the address (like shared.web.outbound.public_transport) closes that.
    """
    check_public_url(runner.host)
    return _build_api_client(
        host=runner.host,
        ca_cert_b64=runner.ca_cert,
        sa_token=runner.service_account_token,
        verify_ssl=runner.verify_ssl,
    )


def resolve_base_app_cluster_client() -> client.ApiClient | None:
    """Resolve the base app cluster: in-cluster tier, then static env vars.

    This is the single source of truth for "which cluster does a tenant with
    no custom cluster configured get" — shared by get_kubernetes_client_for_tenant
    and PlaybookRunner's explicit run_on="tauto" mode, so the two can never
    silently disagree about whether the base app cluster is available.

    Returns:
        A ready-to-use ApiClient, or None if neither tier is available.
    """
    # In-cluster: Tauto's own pod runs inside the target cluster —
    # auto-rotated, zero configuration.
    in_cluster_configuration = _load_in_cluster_config()
    if in_cluster_configuration is not None:
        logger.debug("K8s base app cluster resolved: source=in-cluster")
        return client.ApiClient(in_cluster_configuration)

    # Static env vars: no automatic rotation.
    host = _get_default_host()
    if not host:
        return None

    logger.debug("K8s base app cluster resolved: source=env")
    return _build_api_client(
        host=host,
        ca_cert_b64=_get_default_ca_cert(),
        sa_token=_get_default_sa_token(),
        verify_ssl=_get_default_verify_ssl(),
    )


def get_kubernetes_client_for_tenant(tenant_namespace: str) -> client.ApiClient:
    """Return a Kubernetes API client for the given tenant.

    Resolution order:
      1. External runner: the oldest enabled one.
      2. Base app cluster: see resolve_base_app_cluster_client().

    Args:
        tenant_namespace: The tenant/namespace name (used as the DB name).

    Returns:
        A ready-to-use kubernetes.client.ApiClient.

    Raises:
        RuntimeError: If neither custom nor default cluster is configured.
    """
    runners = enabled_runners(tenant_namespace)
    if runners:
        return client_for_runner(runners[0])

    # 2. Base app cluster (in-cluster, then env vars)
    base_client = resolve_base_app_cluster_client()
    if base_client is None:
        raise RuntimeError(
            "No Kubernetes cluster configured for this tenant and no "
            "default cluster env vars (K8S_DEFAULT_HOST) set."
        )
    return base_client


def get_default_cluster_info() -> dict:
    """Return read-only info about which default cluster tier is active.

    Never returns credentials — only host/verify_ssl/source, for surfacing
    in the cluster config API when a tenant has no custom cluster.
    """
    in_cluster_configuration = _load_in_cluster_config()
    if in_cluster_configuration is not None:
        return {
            "host": in_cluster_configuration.host,
            "verify_ssl": bool(in_cluster_configuration.verify_ssl),
            "source": "in-cluster",
        }
    return {
        "host": _get_default_host(),
        "verify_ssl": _get_default_verify_ssl(),
        "source": "env",
    }
