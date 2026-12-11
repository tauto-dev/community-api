"""
Billing gate — allows or denies new job runs based on the namespace's billing
status, without importing the billing package (Redis + internal HTTP only).

Resolution order:
1. ``BILLING_ENABLED`` unset/false → allow (dark launch).
2. Redis keys ``billing:status:{namespace}`` and ``billing:limit:{namespace}``
   (both written by the billing service), read in one MGET.
3. Cache miss → GET ``{BILLING_API_URL}/internal/v1/billing/status/{ns}`` with
   ``X-Internal-Secret``. That endpoint refreshes both Redis keys itself (with
   the account row's version), so this side never writes them.
4. Both unavailable → allow if ``BILLING_ENFORCEMENT=soft`` (default),
   deny (402) if ``strict``.

Denied statuses: ``unconfigured``, ``blocked``, ``no_payment_method``, and the
voluntary opt-out pair ``canceling``/``canceled`` (each with its own 402
message). ``past_due`` stays allowed while Stripe dunning runs against a real
card; ``customer.subscription.deleted`` flips to blocked.

**Spend limit.** A second, independent signal: a namespace whose period-to-date
spend has met its self-set cap is refused even while its status is perfectly
``active``. Deliberately not a status value — see
``billing.services.spend_limit`` for why the lifecycle and the cap must stay
orthogonal. An absent limit key means "unknown" and allows, matching this
module's fail-open posture; the billing side rewrites it on every sweep.
"""

from __future__ import annotations

import os
from typing import Any, cast

from fastapi import HTTPException, status

from shared.observability.logging import get_logger
from shared.security.internal_client import internal_get

logger = get_logger(__name__)

STATUS_KEY_PREFIX = "billing:status:"
# Mirrors ``billing.services.spend_limit.LIMIT_KEY_PREFIX``, duplicated for the
# same reason the status set below is: the tenant app never imports the billing
# package. Keep the two in step by hand.
LIMIT_KEY_PREFIX = "billing:limit:"
# Mirrors billing/models/BillingAccount.py's set — deliberately duplicated so
# the tenant app never imports the billing package, which means it has to be
# kept in step by hand. ``no_payment_method`` is denied: with no card on file
# there is nothing to invoice against, so runs would accrue cost that can never
# be collected.
RUN_ALLOWED_STATUSES = {"trialing", "active", "past_due"}

_DENIED_DETAIL = (
    "Billing required: start a trial or add a payment method to run jobs in this namespace"
)

# Denied statuses whose generic message would point the user the wrong way.
# ``no_payment_method`` is subscribed with nothing left to charge — "add a card"
# is right, but the namespace is neither on a trial nor unconfigured, so the
# default copy misdescribes how it got here. The voluntary opt-out pair is the
# opposite case: the card is still on file and the fix is "re-enable billing".
# ``canceling`` is the drain window — runs already accepted keep going, new ones
# are refused, which is also exactly what ``no_payment_method`` does.
_DENIED_DETAIL_BY_STATUS = {
    "no_payment_method": (
        "No payment method for this namespace: runs already started "
        "will finish, but no new run can be submitted. Add a card to resume."
    ),
    "canceling": (
        "Billing is being disabled for this namespace: runs already started "
        "will finish, but no new run can be submitted. Re-enable billing to "
        "resume."
    ),
    "canceled": (
        "Billing is disabled for this namespace. Re-enable it to run jobs "
        "again — your data and payment methods are untouched."
    ),
}

# Says what stopped the run, what is still true, and what fixes it. The amount
# is deliberately absent: this side holds a flag, not a figure, and fetching the
# limit to interpolate it would put a database read on the admission path for a
# string the billing page already shows accurately.
_SPEND_LIMIT_DETAIL = (
    "Spending limit reached for this billing period: runs already started will "
    "finish, but no new run can be submitted. Raise or remove the limit in "
    "Billing to resume."
)


def _billing_enabled() -> bool:
    return os.getenv("BILLING_ENABLED", "false").lower() in ("true", "1", "yes")


def _strict_enforcement() -> bool:
    return os.getenv("BILLING_ENFORCEMENT", "soft").lower() == "strict"


def _decode(raw) -> str | None:
    if raw is None:
        return None
    return raw.decode() if isinstance(raw, bytes) else str(raw)


def _signals_from_cache(namespace: str) -> tuple[str | None, bool]:
    """``(status, over_spend_limit)`` from Redis, in one round trip.

    One MGET rather than two GETs: this sits on the run admission path, and the
    two keys are always written together by the billing side, so there is no
    consistency to gain from reading them separately.

    A missing limit key reads as ``False``. It means "billing has not published
    a verdict", not "under the cap" — but treating unknown as blocking would
    refuse every run in the window between a Redis flush and the next sweep, on
    a namespace that may well have no limit at all. The status miss below is
    what drives the HTTP fallback, and that endpoint republishes both keys.
    """
    try:
        from shared.cache.client import get_redis

        # Plain status, plain flag. Billing orders concurrent writes to both
        # using companion version keys that readers never look at — which is
        # what lets these values' formats stay unchanged across deploys.
        # cast: redis stubs type sync `mget` as `Awaitable[Any] | Any`.
        status_raw, limit_raw = cast(
            "list[Any]",
            get_redis().mget(f"{STATUS_KEY_PREFIX}{namespace}", f"{LIMIT_KEY_PREFIX}{namespace}"),
        )
        return _decode(status_raw), _decode(limit_raw) == "1"
    except Exception as exc:
        logger.warning("billing_gate.redis_unavailable", namespace=namespace, error=str(exc))
        return None, False


def _signals_from_billing_api(namespace: str) -> tuple[str | None, bool]:
    """Cache-miss fallback. ``(None, False)`` when billing gave no answer.

    The shared client already logs an unset URL at ERROR and a failed call at
    WARNING; here the two are equivalent, and the caller's soft/strict
    enforcement setting decides what happens next.

    ``spend_limit_reached`` is read with a default, so a billing replica still
    running code that predates the field is read as "not capped" rather than
    blocking every namespace it answers for.
    """
    payload = internal_get("BILLING_API_URL", f"/internal/v1/billing/status/{namespace}")
    if not payload:
        return None, False
    return payload.get("status"), bool(payload.get("spend_limit_reached", False))


def _count_fail_open(namespace: str) -> None:
    """Alertable signal: a blocked namespace may be running because the gate
    could not read its billing status (Redis and the billing API both down)."""
    try:
        from shared.observability.metrics import counter

        counter(
            "tauto_billing_gate_fail_open_total",
            "Runs let through because the billing status was unavailable",
        ).add(1, {"namespace": namespace})
    except Exception:
        pass


def ensure_runs_allowed(namespace: str) -> None:
    """Raise HTTP 402 when the namespace's billing status forbids new runs."""
    if not _billing_enabled():
        return

    status_value, over_limit = _signals_from_cache(namespace)
    if status_value is None:
        # No write-back here: the internal endpoint already refreshed both Redis
        # keys server-side, with the account row's version attached. A second
        # unversioned write from this side would stomp those with bare strings.
        status_value, over_limit = _signals_from_billing_api(namespace)

    if status_value is None:
        if _strict_enforcement():
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail="Billing status unavailable — runs are temporarily disabled",
            )
        logger.warning("billing_gate.fail_open", namespace=namespace)
        _count_fail_open(namespace)
        return

    if status_value not in RUN_ALLOWED_STATUSES:
        logger.info("billing_gate.run_denied", namespace=namespace, status=status_value)
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=_DENIED_DETAIL_BY_STATUS.get(status_value, _DENIED_DETAIL),
        )

    # After the status check, not before: a namespace that is blocked *and* over
    # its cap should hear about the blocking first, since that is the condition
    # raising the limit would not fix.
    if over_limit:
        logger.info("billing_gate.spend_limit_denied", namespace=namespace, status=status_value)
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=_SPEND_LIMIT_DETAIL,
        )
