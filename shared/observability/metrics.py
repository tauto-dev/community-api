"""Central OTel instrument registry for Tauto API services.

Before this module, every sweep/route that emitted a metric hand-rolled its
own ``@functools.cache def _instruments(): ...`` block (see git history of
``billing/services/usage_reporter.py``, ``root/cloud/services/namespace_reaper.py``,
etc.) — same shape, copy-pasted per module, and in one case (``tauto_runs_total``
in both ``tenant/routes/v1/plays.py`` and ``tenant/routes/v1/runs.py``) two
independent cache entries silently created two instrument objects for the same
metric name.

Call one of the factories below instead. Each is cached by its arguments, so
two callers asking for the same ``name`` always get back the identical OTel
instrument — real deduplication, not just per-module memoisation. Importing
this module still never depends on telemetry being initialised: the meter is
only fetched inside the cached factory body, on first call, exactly like the
blocks it replaces.

Naming: every metric name here is prefixed ``tauto_`` and matches the
``tauto_*`` wildcard in ``metric_policy.fleet_metric_views``, so cardinality
stays bounded by that view's attribute allowlist regardless of which module
records to it.
"""

from __future__ import annotations

import functools

# No return-type annotations — matching the un-annotated style of the
# ``_instruments()`` blocks this module replaces.


@functools.cache
def counter(name: str, description: str, unit: str = "1"):
    """Return a cached OTel Counter, created once per ``name``."""
    from shared.observability.telemetry import get_meter

    return get_meter().create_counter(name=name, description=description, unit=unit)


@functools.cache
def gauge(name: str, description: str, unit: str = "1"):
    """Return a cached :class:`LatestValue` gauge (supports ``.set()``), created once per ``name``.

    Not the SDK's synchronous Gauge: that one drops out of every export after
    the first, which silenced the staleness alerts (see ``LatestValue``).
    """
    from shared.observability.metric_policy import LatestValue
    from shared.observability.telemetry import get_meter

    return LatestValue(get_meter(), name=name, description=description, unit=unit)


@functools.cache
def fleet_window_max(name: str, description: str, unit: str = "1"):
    """Return a cached :class:`FleetWindowMax`, created once per ``name``."""
    from shared.observability.metric_policy import FleetWindowMax
    from shared.observability.telemetry import get_meter

    return FleetWindowMax(get_meter(), name=name, description=description, unit=unit)
