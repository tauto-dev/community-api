"""Shared helpers for the periodic background sweeps.

Every app runs N replicas, and every replica starts its sweep threads at
lifespan startup. A rollout starts those replicas within seconds of each
other, so without jitter their ticks stay aligned for the life of the
deployment: all N wake at the same instant, all N contend for the same
advisory locks, and all N hit Stripe and the Kubernetes API together. The
load is identical on average and awful at the peak.

Kept here rather than duplicated per sweeper so tests have one place to pin
(see ``jittered_interval``'s note on determinism).
"""

from __future__ import annotations

import random

# ±15%. Enough to pull a fleet apart within a few ticks, small enough that a
# sweep's effective cadence is still recognisably its configured interval —
# which matters because those intervals are tuned against real budgets:
# billing lag, Stripe rate limits, how long a run may sit unreconciled.
JITTER_RATIO = 0.15


def jittered_interval(seconds: float) -> float:
    """Return *seconds* spread by ±``JITTER_RATIO``.

    Tests that assert on an exact sleep duration should patch this function to
    the identity rather than seeding ``random`` — what they are testing is
    almost always the sweep body, not the spacing.
    """
    return seconds * random.uniform(1.0 - JITTER_RATIO, 1.0 + JITTER_RATIO)  # noqa: S311
