"""Error tracking bootstrap — any Sentry-protocol server (GlitchTip, Sentry, ...).

  SENTRY_DSN=http://<key>@<host>:8000/<project-id>
      Activates error capture. Copy the DSN from a project's settings page in
      the error tracker UI after creating an org/project there.

Not enabled by default, so development environments incur zero overhead —
same contract as shared.observability.telemetry's METRICS_ENABLED /
OTEL_EXPORTER_OTLP_ENDPOINT gates.

Deliberately does NOT use sentry_sdk's own tracing (``traces_sample_rate=0``)
or its OTel integration (``instrumenter="otel"`` / the newer OTLPIntegration):
GlitchTip has no OTLP ingestion endpoint, and turning sentry_sdk's tracing on
at all would double-instrument FastAPI on top of the OTel FastAPIInstrumentor
telemetry.py already installs. Instead ``before_send`` stamps the *already
active* OTel trace/span id onto the error event as tags — that's the entire
cross-tool integration: paste a GlitchTip issue's trace id into Grafana's
trace search and land on the exact request that raised it.

Usage (in app.py lifespan, alongside init_telemetry):
    from shared.observability.sentry import init_error_tracking

    init_error_tracking("tauto-root")
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

from shared.env import deployment_label

if TYPE_CHECKING:
    from sentry_sdk._types import Event, Hint

logger = logging.getLogger(__name__)

_initialized = False


def init_error_tracking(service_name: str) -> None:
    """Initialise error tracking for a Tauto service. Safe to call multiple times."""
    global _initialized

    if _initialized:
        return
    _initialized = True

    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn:
        logger.info("Error tracking: no export mode active (set SENTRY_DSN to enable)")
        return

    try:
        import sentry_sdk

        sentry_sdk.init(
            dsn=dsn,
            environment=deployment_label(),
            release=os.getenv("APP_VERSION", "0.1.0"),
            server_name=service_name,
            traces_sample_rate=0,  # OTel (telemetry.py) is the trace source of truth, not this SDK
            send_default_pii=False,
            before_send=_stamp_otel_trace,
        )
        logger.info(
            "Error tracking initialised for service '%s' -> Sentry-compatible server", service_name
        )
    except Exception as exc:
        logger.warning("Error tracking setup failed: %s", exc)


def _stamp_otel_trace(event: Event, hint: Hint) -> Event:
    """Attach the currently active OTel trace/span id as tags. Never raises."""
    try:
        from opentelemetry import trace

        span_context = trace.get_current_span().get_span_context()
        if span_context.is_valid:
            tags = event.setdefault("tags", {})
            tags["otel_trace_id"] = format(span_context.trace_id, "032x")
            tags["otel_span_id"] = format(span_context.span_id, "016x")
    except Exception:
        pass
    return event
