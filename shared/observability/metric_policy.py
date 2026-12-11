"""Bound tenant-related metric state independently of historical fleet size."""

import time
from threading import Lock

from opentelemetry.metrics import Observation
from opentelemetry.sdk.metrics.view import View


def fleet_metric_views() -> list[View]:
    """Keep finite business dimensions; sum connection usage across pools."""
    return [
        View(
            instrument_name="tauto_*",
            attribute_keys={"action", "event", "resource", "kind", "over_billed"},
        ),
        View(instrument_name="db.client.connections.usage", attribute_keys={"state"}),
    ]


class LatestValue:
    """Gauge that reports its last ``set()`` value on every collection.

    The SDK's synchronous Gauge exports a value only in the collection right
    after ``set()``; the series then goes stale in Prometheus. For the
    last-success timestamps that is fatal: a stalled sweep stops reporting,
    so ``time() - gauge > budget`` has nothing to evaluate and the alert stays
    silent exactly when it should fire. Unset (sweep disabled) reports nothing.
    """

    def __init__(self, meter, *, name: str, description: str, unit: str):
        self._lock = Lock()
        self._value: float | None = None
        meter.create_observable_gauge(
            name=name, description=description, unit=unit, callbacks=[self._observe]
        )

    def set(self, value: float) -> None:
        with self._lock:
            self._value = value

    def _observe(self, _options):
        with self._lock:
            return [] if self._value is None else [Observation(self._value)]


class FleetWindowMax:
    """Maximum observed fleet sample in the last 300 one-second buckets.

    This is a recent-observation peak, not the latest value of every tenant.
    No tenant keys are retained. Collection is non-destructive so independent
    Prometheus and OTLP readers observe the same window. Empty windows emit zero.
    """

    _WINDOW_SECONDS = 300

    def __init__(self, meter, *, name: str, description: str, unit: str):
        self._lock = Lock()
        self._buckets: list[tuple[int, float] | None] = [None] * self._WINDOW_SECONDS
        meter.create_observable_gauge(
            name=name, description=description, unit=unit, callbacks=[self._observe]
        )

    def set(self, value: float) -> None:
        with self._lock:
            second = int(time.monotonic())
            index = second % self._WINDOW_SECONDS
            previous = self._buckets[index]
            maximum = max(previous[1], value) if previous and previous[0] == second else value
            self._buckets[index] = (second, maximum)

    def _observe(self, _options):
        with self._lock:
            second = int(time.monotonic())
            maximum = max(
                (
                    bucket[1]
                    for bucket in self._buckets
                    if bucket is not None and second - self._WINDOW_SECONDS < bucket[0] <= second
                ),
                default=0,
            )
        return [Observation(maximum)]
