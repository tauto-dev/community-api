"""Building the OpenTelemetry providers, exporters and propagator.

Each ``_setup_*`` function installs its provider globally and returns it;
``telemetry.init_telemetry`` keeps the returned providers."""

from __future__ import annotations

import copy
import logging
import os

from opentelemetry.sdk.trace import SpanProcessor

from shared.env import deployment_label

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Resource
# ---------------------------------------------------------------------------


def _build_resource(service_name: str):
    from opentelemetry.sdk.resources import SERVICE_NAME, SERVICE_VERSION, Resource

    return Resource.create(
        {
            SERVICE_NAME: service_name,
            SERVICE_VERSION: os.getenv("APP_VERSION", "0.1.0"),
            "deployment.environment": deployment_label(),
        }
    )


# ---------------------------------------------------------------------------
# Traces
# ---------------------------------------------------------------------------


class _BaggageSpanEnrichor(SpanProcessor):
    """Promote selected baggage keys onto every span that starts.

    FastAPIInstrumentor already extracts W3C baggage from incoming requests
    (see ``_setup_propagator`` below), but baggage lives on the context, not
    the span, so nothing lands in a trace backend unless something copies it
    across. This is that something — it is what lets ``namespace``/``user``
    ride an entire browser-to-API trace without every handler setting span
    attributes by hand.

    Deliberately span-only, never a metric attribute: ``metric_policy``'s
    ``fleet_metric_views`` whitelist keeps these dimensions off ``tauto_*``
    counters/gauges, so this class must not be used to attach them to a
    metric — that would reopen the cardinality that view exists to bound.
    """

    _KEYS = ("namespace", "user", "run_id")

    def on_start(self, span, parent_context=None) -> None:
        from opentelemetry import baggage

        ctx_baggage = baggage.get_all(parent_context)
        for key in self._KEYS:
            value = ctx_baggage.get(key)
            if value is not None:
                span.set_attribute(key, value)

    def on_end(self, span) -> None:
        pass

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


def _setup_traces(service_name: str, otlp_mode: bool, protocol: str):
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = _build_resource(service_name)
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(_BaggageSpanEnrichor())

    if otlp_mode:
        endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
        try:
            exporter = _build_span_exporter(protocol, endpoint)
            provider.add_span_processor(BatchSpanProcessor(exporter))
            logger.info("OTLP trace exporter (%s) -> %s", protocol, endpoint)
        except Exception as exc:
            logger.warning("OTLP trace exporter setup failed: %s", exc)

    trace.set_tracer_provider(provider)
    return provider


def _build_span_exporter(protocol: str, endpoint: str | None):
    """Instantiate the correct SpanExporter for the given protocol."""
    if protocol == "grpc":
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

        # gRPC endpoint: host:port or http://host:port  (no path suffix)
        return OTLPSpanExporter(endpoint=endpoint)
    else:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # type: ignore[assignment]
            OTLPSpanExporter,
        )

        # HTTP endpoint must include the signal path
        ep = (endpoint or "").rstrip("/") + "/v1/traces"
        return OTLPSpanExporter(endpoint=ep)


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


def _setup_metrics(service_name: str, metrics_mode: bool, otlp_mode: bool, protocol: str):
    from opentelemetry import metrics
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

    from shared.observability.metric_policy import fleet_metric_views

    resource = _build_resource(service_name)
    readers: list = []

    # Pull mode -- Prometheus scraping via /metrics endpoint
    if metrics_mode:
        try:
            from opentelemetry.exporter.prometheus import PrometheusMetricReader

            readers.append(PrometheusMetricReader())
            logger.info("Prometheus metric reader active -> scrape /metrics")
        except Exception as exc:
            logger.warning("Prometheus metric reader setup failed: %s", exc)

    # Push mode -- OTLP metrics export every 30 s
    if otlp_mode:
        endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
        try:
            exporter = _build_metric_exporter(protocol, endpoint)
            readers.append(PeriodicExportingMetricReader(exporter, export_interval_millis=30_000))
            logger.info("OTLP metric exporter (%s) -> %s (every 30 s)", protocol, endpoint)
        except Exception as exc:
            logger.warning("OTLP metric exporter setup failed: %s", exc)

    provider = MeterProvider(resource=resource, metric_readers=readers, views=fleet_metric_views())
    metrics.set_meter_provider(provider)
    return provider


def _build_metric_exporter(protocol: str, endpoint: str | None):
    """Instantiate the correct MetricExporter for the given protocol."""
    if protocol == "grpc":
        from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter

        return OTLPMetricExporter(endpoint=endpoint)
    else:
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import (  # type: ignore[assignment]
            OTLPMetricExporter,
        )

        ep = (endpoint or "").rstrip("/") + "/v1/metrics"
        return OTLPMetricExporter(endpoint=ep)


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------


def _without_structlog_meta(record: logging.LogRecord) -> logging.LogRecord:
    """Copy of ``record`` without structlog's ``_logger``/``_name`` extras.

    ``ProcessorFormatter.wrap_for_formatter`` stashes the structlog logger
    object and method name on every record; the stdout formatter needs them,
    but the OTel handler would export them as log attributes (an object repr
    on every line). A filter returning a record (Python 3.12+) swaps it for
    this handler only, so the stdout handler keeps the original.
    """
    record = copy.copy(record)
    record.__dict__.pop("_logger", None)
    record.__dict__.pop("_name", None)
    if isinstance(record.msg, dict):
        record.msg = _exportable(record.msg)
    return record


_PRIMITIVES = (str, int, float, bool, type(None))


def _exportable(event_dict: dict) -> dict:
    """The structlog event dict becomes the OTLP log body verbatim.

    Two things break that: a non-primitive value (``error=exc``) makes the OTLP
    encoder reject the whole batch, and in pretty mode ``exc_info=True`` is
    still unrendered, so Loki got no traceback. Filters run synchronously in
    the ``except`` block, so ``sys.exc_info()`` is still the live exception.
    """
    import structlog

    body = dict(event_dict)
    if body.get("exc_info"):
        body = dict(structlog.processors.format_exc_info(None, "", body))
    body.pop("exc_info", None)
    return {k: v if isinstance(v, _PRIMITIVES) else str(v) for k, v in body.items()}


def _setup_logging(service_name: str, otlp_mode: bool, protocol: str) -> None:
    """Configure OpenTelemetry log export when OTLP is enabled."""
    if not otlp_mode:
        return

    try:
        from opentelemetry._logs import set_logger_provider
        from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
        from opentelemetry.sdk._logs.export import BatchLogRecordProcessor

        resource = _build_resource(service_name)
        provider = LoggerProvider(resource=resource)

        endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
        exporter = _build_log_exporter(protocol, endpoint)
        provider.add_log_record_processor(BatchLogRecordProcessor(exporter))

        set_logger_provider(provider)

        # Attach an OTel LoggingHandler to the Python root logger so that
        # all stdlib log records are forwarded to the OTLP pipeline.
        otel_handler = LoggingHandler(level=logging.NOTSET, logger_provider=provider)
        otel_handler.addFilter(_without_structlog_meta)
        logging.getLogger().addHandler(otel_handler)

        logger.info("OTLP log exporter (%s) -> %s", protocol, endpoint)
    except Exception as exc:
        logger.warning("OTLP log exporter setup failed: %s", exc)


def _build_log_exporter(protocol: str, endpoint: str | None):
    """Instantiate the correct LogExporter for the given protocol."""
    if protocol == "grpc":
        from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter

        return OTLPLogExporter(endpoint=endpoint)
    else:
        from opentelemetry.exporter.otlp.proto.http._log_exporter import (  # type: ignore[assignment]
            OTLPLogExporter,
        )

        ep = (endpoint or "").rstrip("/") + "/v1/logs"
        return OTLPLogExporter(endpoint=ep)


# ---------------------------------------------------------------------------
# Auto-instrumentors
# ---------------------------------------------------------------------------


def _setup_propagator() -> None:
    """Configure the global W3C TraceContext + Baggage propagator.

    The OTEL Python SDK defaults to NoOpTextMapPropagator, so FastAPIInstrumentor
    cannot extract upstream trace context from incoming ``traceparent`` headers
    unless this is called explicitly.  Without it, every service starts a new
    root trace instead of continuing the span hierarchy from the frontend.
    """
    from opentelemetry.baggage.propagation import W3CBaggagePropagator
    from opentelemetry.propagate import set_global_textmap
    from opentelemetry.propagators.composite import CompositePropagator
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

    set_global_textmap(
        CompositePropagator(
            [
                TraceContextTextMapPropagator(),
                W3CBaggagePropagator(),
            ]
        )
    )
    logger.debug("W3C TraceContext + Baggage propagator configured")
