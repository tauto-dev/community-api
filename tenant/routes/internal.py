"""Internal service-to-service routes (X-Internal-Secret).

Used by the root API's namespace creation and purger. Tenant database
provisioning and Kubernetes teardown live here rather than in root because
everything they need — the tenant schema and migrations, the tenant-aware client
factory, the registered-cluster lookup, the manager itself — is tenant code, and
root does not ship the tenant package (the same rule billing follows).
"""

from __future__ import annotations

from functools import partial

from fastapi import APIRouter, HTTPException, status

from shared.observability.logging import get_logger
from shared.security.auth import InternalAuth
from shared.security.namespace_names import is_valid_namespace_name
from tenant.models.KubernetesManager import KubernetesManager
from tenant.services.kubernetes_config import client_for_runner, resolve_base_app_cluster_client
from tenant.services.runner_lookup import list_runners
from tenant.services.tenant_provisioning import DatabaseExists, provision_tenant_database

logger = get_logger(__name__)

router = APIRouter(prefix="/internal/v1/tenant", tags=["internal"])


@router.post("/provision/{namespace}", status_code=status.HTTP_201_CREATED)
def internal_provision_route(namespace: str, _: InternalAuth):
    """Create the database of a new namespace and migrate it to head.

    Called by root's namespace creation before it commits the namespace row.
    409: a database with this name already exists, and is left untouched. 500:
    the migrations failed, and the database created here is dropped again.
    """
    if not is_valid_namespace_name(namespace):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Invalid namespace name")
    try:
        provision_tenant_database(namespace)
    except DatabaseExists:
        raise HTTPException(status.HTTP_409_CONFLICT, "Database already exists") from None
    except Exception:
        logger.exception("tenant.provision_failed", namespace=namespace)
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "Tenant database provisioning failed"
        ) from None
    logger.info("tenant.provisioned", namespace=namespace)
    return {"provisioned": True}


@router.post("/purge/{namespace}")
async def internal_purge_route(namespace: str, _: InternalAuth):
    """Delete the tenant's Kubernetes namespace, and everything inside it.

    Every tenant that has ever run a play owns a namespace on the execution
    cluster, holding Jobs, ConfigMaps and — the reason this matters — Secrets
    with SSH keys, git credentials and VPN material. Nothing deleted it until
    now; ``KubernetesManager.delete_namespace`` existed with no callers.

    Foreground propagation, so the reply means the contents are going too.

    Called before the tenant database is dropped: the clusters this namespace
    lives on are the tenant's registered runners plus the managed default, and
    that lookup needs the database alive.

    Idempotent — a namespace that is already gone reports success, so the purger
    can retry a failed sweep without special-casing.
    """
    # A tenant may own a namespace on every cluster it ever ran on: each
    # external runner, and the app cluster.
    clients = [("app", resolve_base_app_cluster_client)]
    clients += [(r.name, partial(client_for_runner, r)) for r in list_runners(namespace)]
    failures = []
    for cluster, make_client in clients:
        try:
            api_client = make_client()
            if api_client is None:
                continue
            ok, detail, code = KubernetesManager(api_client).delete_namespace(namespace)
        except Exception as exc:
            ok, detail, code = False, str(exc), None
        if not ok and code != 404:
            logger.error(
                "tenant.k8s_purge_failed",
                namespace=namespace,
                cluster=cluster,
                status=code,
                detail=str(detail),
            )
            failures.append(f"{cluster}: {detail}")

    if failures:
        return {"deleted": False, "detail": "; ".join(failures)}
    logger.info("tenant.k8s_purged", namespace=namespace, clusters=len(clients))
    return {"deleted": True, "detail": "namespace deleted"}
