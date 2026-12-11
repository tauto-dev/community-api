"""
OpenTelemetry bootstrap for Tauto API services.

Two independent observability modes, each activated by an environment variable:

  METRICS_ENABLED=true
      Adds a PrometheusMetricReader and exposes GET /metrics in Prometheus text
      format. Use this when a Prometheus-compatible scraper (Prometheus, Grafana
      Alloy, VictoriaMetrics, Datadog Agent...) pulls metrics from the service.

  OTEL_EXPORTER_OTLP_ENDPOINT=http://<host>:4318   (HTTP, default port 4318)
  OTEL_EXPORTER_OTLP_ENDPOINT=http://<host>:4317   (gRPC, default port 4317)
      Activates OTLP export of traces AND metrics to an OpenTelemetry Collector
      or any OTLP-compatible backend (Grafana Tempo, Jaeger, Honeycomb...).

      Transport is selected with OTEL_EXPORTER_OTLP_PROTOCOL:
        http/protobuf  (default) -- OTLP over HTTP, JSON-encoded protobuf
        grpc                     -- OTLP over gRPC (lower overhead, bidirectional stream)

Both modes can be enabled simultaneously.
Neither is enabled by default, so development environments incur zero export overhead.

Usage (in app.py lifespan):
    from shared.observability.telemetry import init_telemetry, instrument_app, is_metrics_enabled

    init_telemetry("tauto-root")   # once at startup

Optional manual instrumentation:
    from shared.observability.telemetry import get_tracer, get_meter

    tracer = get_tracer()
    meter  = get_meter()

Environment variables:
    METRICS_ENABLED                 true/1/yes -> expose /metrics (Prometheus scrape)
    OTEL_EXPORTER_OTLP_ENDPOINT     Base URL for OTLP export
                                    HTTP:  http://host:4318
                                    gRPC:  http://host:4317  (or host:4317)
    OTEL_EXPORTER_OTLP_PROTOCOL     http/protobuf (default) | grpc
    OTEL_SERVICE_NAME               Override service name label
    APP_VERSION                     Reported as service.version resource attribute
    DEPLOYMENT_ENV                  Reported as deployment.environment (default: development)
"""

from __future__ import annotations

import logging
import os

from shared.observability import telemetry_setup

logger = logging.getLogger(__name__)

# Module-level singletons -- set once by init_telemetry()
_tracer_provider = None


_meter_provider = None


_service_name: str = "tauto"


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------


def is_metrics_enabled() -> bool:
    """Return True when the Prometheus /metrics scrape endpoint should be active."""
    return os.getenv("METRICS_ENABLED", "false").lower() in ("true", "1", "yes")


def is_otlp_enabled() -> bool:
    """Return True when OTLP push export is configured."""
    return bool(os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip())


def get_otlp_protocol() -> str:
    """
    Return the configured OTLP transport protocol.

    Reads OTEL_EXPORTER_OTLP_PROTOCOL (OTel standard env var).
    Returns 'grpc' or 'http/protobuf' (default).
    """
    proto = os.getenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf").strip().lower()
    if proto == "grpc":
        return "grpc"
    return "http/protobuf"


def get_tracer(name: str = "tauto"):
    """Return a tracer from the configured TracerProvider."""
    from opentelemetry import trace

    return trace.get_tracer(name)


def get_meter(name: str = "tauto"):
    """Return a meter from the configured MeterProvider."""
    from opentelemetry import metrics

    return metrics.get_meter(name)


# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------


def init_telemetry(service_name: str = "tauto") -> None:
    """
    Initialise OpenTelemetry tracing and metrics for a Tauto service.

    Safe to call multiple times -- subsequent calls are no-ops.

    Mode selection (independent, both can be active at once):
      - METRICS_ENABLED=true        -> PrometheusMetricReader (pull / scrape)
      - OTEL_EXPORTER_OTLP_ENDPOINT -> OTLP export, transport via
                                       OTEL_EXPORTER_OTLP_PROTOCOL (push)

    If neither mode is enabled, providers are initialised with no exporters so
    all instrumentation code still compiles and runs, but nothing is exported.
    """
    global _tracer_provider, _meter_provider, _service_name

    if _tracer_provider is not None:
        return  # already initialised

    _service_name = os.getenv("OTEL_SERVICE_NAME", service_name)

    metrics_mode = is_metrics_enabled()
    otlp_mode = is_otlp_enabled()
    protocol = get_otlp_protocol()

    if not metrics_mode and not otlp_mode:
        logger.info(
            "Telemetry: no export mode active "
            "(set METRICS_ENABLED=true or OTEL_EXPORTER_OTLP_ENDPOINT to enable)"
        )

    _tracer_provider = telemetry_setup._setup_traces(_service_name, otlp_mode, protocol)
    _meter_provider = telemetry_setup._setup_metrics(
        _service_name, metrics_mode, otlp_mode, protocol
    )
    telemetry_setup._setup_logging(_service_name, otlp_mode, protocol)
    telemetry_setup._setup_propagator()
    _register_instrumentors()

    active = []
    if metrics_mode:
        active.append("prometheus-scrape (/metrics)")
    if otlp_mode:
        endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
        active.append(f"otlp-{protocol} traces+metrics+logs ({endpoint})")

    logger.info(
        "OpenTelemetry initialised for service '%s' -- modes: %s",
        _service_name,
        ", ".join(active) if active else "none (no exporters)",
    )


def _register_instrumentors() -> None:
    """Register library instrumentors that patch at import time."""

    # SQLAlchemy
    try:
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

        SQLAlchemyInstrumentor().instrument()
        logger.debug("SQLAlchemy instrumentor registered")
    except Exception as exc:
        logger.warning("SQLAlchemy instrumentor failed: %s", exc)

    # Redis
    try:
        from opentelemetry.instrumentation.redis import RedisInstrumentor

        RedisInstrumentor().instrument()
        logger.debug("Redis instrumentor registered")
    except Exception as exc:
        logger.warning("Redis instrumentor failed: %s", exc)

    # HTTPX -- outbound calls (Keycloak, Kubernetes API)
    try:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        HTTPXClientInstrumentor().instrument()
        logger.debug("HTTPX instrumentor registered")
    except Exception as exc:
        logger.warning("HTTPX instrumentor failed: %s", exc)


def instrument_app(app) -> None:
    """
    Instrument a FastAPI app instance with OTel tracing.
    Call this inside create_app(), on the app it returns: each wsgi.py serves
    its own create_app() instance, so a module-level call misses it.

    Health probes and /metrics are excluded to avoid trace noise.
    """
    try:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(
            app,
            excluded_urls="health,ready,live,metrics",
        )
        logger.debug("FastAPI instrumentor applied to app")
    except Exception as exc:
        logger.warning("FastAPI instrumentor failed: %s", exc)
