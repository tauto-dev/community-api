"""Short-lived claims on a scarce resource by runs still being submitted.

A run counts against a limited resource (a runner's concurrency cap, a
one-run-at-a-time VPN network) from the moment it is admitted, but its Run row
— what the database counts — only exists once its Job is created. A claim
covers that gap: one Redis sorted set per resource (member = job name, score =
expiry), visible to every replica, released when ``run`` returns and expiring
on its own if the submitting replica dies.
"""

import time
from functools import wraps

from redis.exceptions import RedisError

from shared.cache.client import get_redis
from shared.observability.logging import get_logger

logger = get_logger(__name__)

# Longer than any submission takes to persist its Run row; only a crashed
# submitter ever relies on it.
CLAIM_TTL_SECONDS = 300


class ClaimSet:
    """Claims on one kind of resource, keyed by namespace and resource id."""

    def __init__(self, kind: str) -> None:
        self.kind = kind

    def key(self, namespace: str, resource_id: int) -> str:
        return f"tauto:{self.kind}:{namespace}:{resource_id}"

    def counts(self, namespace: str, resource_ids: list[int]) -> dict[int, int]:
        """Live claims per resource. Redis down counts as none: the database
        still bounds the load, a burst may just overshoot by its in-flight runs."""
        now = time.time()
        try:
            pipe = get_redis().pipeline()
            for resource_id in resource_ids:
                pipe.zremrangebyscore(self.key(namespace, resource_id), "-inf", now)
                pipe.zcard(self.key(namespace, resource_id))
            counts = pipe.execute()[1::2]
        except RedisError as e:
            logger.warning(
                "run.claims_unavailable", kind=self.kind, namespace=namespace, error=str(e)
            )
            return {}
        return dict(zip(resource_ids, counts, strict=True))

    def add(self, namespace: str, resource_id: int, job_name: str) -> None:
        key = self.key(namespace, resource_id)
        try:
            pipe = get_redis().pipeline()
            pipe.zadd(key, {job_name: time.time() + CLAIM_TTL_SECONDS})
            pipe.expire(key, CLAIM_TTL_SECONDS)
            pipe.execute()
        except RedisError as e:
            logger.warning(
                "run.claim_failed",
                kind=self.kind,
                namespace=namespace,
                job_name=job_name,
                error=str(e),
            )

    def release(self, namespace: str, resource_id: int, job_name: str) -> None:
        try:
            get_redis().zrem(self.key(namespace, resource_id), job_name)
        except RedisError as e:
            # Harmless: the claim expires after CLAIM_TTL_SECONDS.
            logger.warning(
                "run.claim_release_failed", kind=self.kind, namespace=namespace, error=str(e)
            )


RUNNER_CLAIMS = ClaimSet("runner_claims")
NETWORK_CLAIMS = ClaimSet("vpn_claims")


def releases_run_claims(method):
    """Drop the run's claims once ``run`` returns: by then its Run row exists
    (and counts in the database) or never will."""

    @wraps(method)
    def run(self, play, fernet_key, job_name, namespace, *args, **kwargs):
        try:
            return method(self, play, fernet_key, job_name, namespace, *args, **kwargs)
        finally:
            runner_id, self._runner_claim = getattr(self, "_runner_claim", None), None
            network_id, self._network_claim = getattr(self, "_network_claim", None), None
            if runner_id is not None:
                RUNNER_CLAIMS.release(namespace, runner_id, job_name)
            if network_id is not None:
                NETWORK_CLAIMS.release(namespace, network_id, job_name)

    return run
