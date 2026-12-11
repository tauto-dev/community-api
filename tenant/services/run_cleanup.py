"""Delete everything a run created in its namespace — every step, every time.

A failed step (403, 500, timeout…) never stops the next one: a run whose final
log capture or one Secret delete failed must still not leave its Job, its
other Secrets (VPN config included) or a log finalizer behind.
"""

from tenant.services.run_log_retention import release_job_log_retention

CONFIGMAP_SUFFIXES = ("-env",)
SECRET_SUFFIXES = (
    "-inventory",
    "-ssh-keys",
    "-git-auth",
    "-vault",
    "-galaxy",
    "-survey",  # survey answers (tenant/services/survey.py)
    "-source",  # inventory sync (tenant/services/inventory_sync.py)
    "-vpn-ts",
    "-vpn-wg",
    "-vpn-ovpn",
)


def _steps(kube, job_name: str, namespace: str):
    for suffix in CONFIGMAP_SUFFIXES:
        yield f"configmap {suffix}", lambda s=suffix: kube.delete_configmap(job_name + s, namespace)
    for suffix in SECRET_SUFFIXES:
        yield f"secret {suffix}", lambda s=suffix: kube.delete_secret(job_name + s, namespace)
    # Before the delete: a Foreground job delete waits on its pods, and a pod
    # still carrying our log finalizer would never go away.
    yield "log finalizer", lambda: release_job_log_retention(kube, job_name, namespace)
    yield "job", lambda: kube.delete_job(job_name, namespace)


def delete_run_resources(kube, job_name: str, namespace: str) -> list[str]:
    """Run every delete step; return one short line per step that failed."""
    failed = []
    for name, step in _steps(kube, job_name, namespace):
        try:
            result = step()
        except Exception as exc:  # noqa: BLE001 — keep going, report below
            status = getattr(exc, "status", None)
            failed.append(f"{name}: HTTP {status}" if status else f"{name}: {type(exc).__name__}")
            continue
        # KubernetesManager delete helpers report errors as (False, body, status).
        if isinstance(result, tuple) and result and not result[0]:
            failed.append(f"{name}: HTTP {result[2]}")
    return failed
