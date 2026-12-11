"""Redis liveness marker for the replica monitoring a run.

Ansible runs execute as real Kubernetes Jobs, so the workload survives the API
pod that submitted it — but only that pod monitors it. When it dies (rollout,
scale-down, OOM) nobody re-attaches: the run sits "running" with frozen logs
until the reconciler force-fails it on timeout, even if the Job actually
succeeded. That loses the run's real outcome and its billed duration.

So every monitor publishes a short-lived heartbeat while it polls. A monitor
that dies simply stops refreshing, the key expires, and the reconciler adopts
the run by taking that key with ``SET NX`` — the claim is atomic, so exactly
one replica re-attaches even when several sweep at the same moment.

The key must be *shared* state, not an in-process "runs I monitor" set: a
replica can only tell "nobody is monitoring this" from "another live replica
is monitoring this" by reading state every replica writes.
"""

from __future__ import annotations

import os

from shared.cache.client import get_redis
from shared.observability.logging import get_logger

logger = get_logger(__name__)

# How often a monitor polls Kubernetes — and therefore how often it refreshes
# its heartbeat. Owned here so the TTL below can never drift from it.
RUN_MONITOR_POLL_INTERVAL_SECONDS = float(os.getenv("RUN_MONITOR_POLL_INTERVAL_SECONDS", "3"))

# Three missed refreshes before a run looks orphaned, floored at 30s: a single
# slow Kubernetes poll cycle must never make a healthy monitor look dead, and
# adoption latency is bounded by the reconciler's cluster-check interval
# (RECONCILER_K8S_CHECK_INTERVAL_SECONDS, 300s) anyway — not by this TTL.
HEARTBEAT_TTL_SECONDS = max(int(RUN_MONITOR_POLL_INTERVAL_SECONDS * 3), 30)


def _key(namespace: str, job_name: str) -> str:
    return f"tauto:run_monitor:{namespace}:{job_name}"


def claim_run_monitor(namespace: str, job_name: str, owner: bytes) -> bool:
    """Take the monitoring claim for a run, iff nobody currently holds it.

    One ``SET NX EX`` round trip does both halves of the decision: the absence
    of the key *is* the "this run is orphaned" signal, and winning the write
    *is* the claim — so concurrent sweeps cannot all adopt the same run.

    Returns False when the key is held (a live monitor, or a replica that just
    adopted) and when Redis is unreachable: not adopting is the safe failure,
    double-monitoring is not.
    """
    try:
        return bool(
            get_redis().set(_key(namespace, job_name), owner, ex=HEARTBEAT_TTL_SECONDS, nx=True)
        )
    except Exception as exc:  # noqa: BLE001 - never let Redis abort a sweep
        logger.warning(
            "run.monitor_claim_failed",
            namespace=namespace,
            job_name=job_name,
            error=exc,
        )
        return False


def touch_run_monitor(namespace: str, job_name: str, owner: bytes) -> bool:
    """Renew only the exact claim we acquired; never overwrite a successor."""
    try:
        return bool(
            get_redis().eval(
                'if redis.call("GET", KEYS[1]) == ARGV[1] then '
                'return redis.call("EXPIRE", KEYS[1], ARGV[2]) end return 0',
                1,
                _key(namespace, job_name),
                owner,
                HEARTBEAT_TTL_SECONDS,
            )
        )
    except Exception as exc:  # noqa: BLE001 - fail closed without crashing the heartbeat loop
        logger.warning(
            "run.monitor_heartbeat_failed",
            namespace=namespace,
            job_name=job_name,
            error=exc,
        )
        return False


def clear_run_monitor(namespace: str, job_name: str, owner: bytes) -> None:
    """Release only our token, including after expiry/re-adoption by a replica."""
    try:
        get_redis().eval(
            'if redis.call("GET", KEYS[1]) == ARGV[1] then '
            'return redis.call("DEL", KEYS[1]) end return 0',
            1,
            _key(namespace, job_name),
            owner,
        )
    except Exception as exc:  # noqa: BLE001 - the TTL clears it anyway
        logger.warning(
            "run.monitor_claim_release_failed",
            namespace=namespace,
            job_name=job_name,
            error=exc,
        )
