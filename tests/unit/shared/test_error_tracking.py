"""shared.observability.sentry — the before_send hook is the only real logic
here (init_error_tracking itself is a thin, side-effecting env-gate, same
shape as telemetry.init_telemetry). SENTRY_DSN unset must cost nothing.
"""

from __future__ import annotations

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from shared.observability import sentry

pytestmark = pytest.mark.unit


def test_stamp_otel_trace_attaches_active_trace_and_span_ids():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test")

    with tracer.start_as_current_span("test-span"):
        event = sentry._stamp_otel_trace({}, {})

    tags = event["tags"]
    assert len(tags["otel_trace_id"]) == 32
    assert len(tags["otel_span_id"]) == 16
    provider.shutdown()


def test_stamp_otel_trace_without_active_span_adds_nothing():
    # No span started -> current span is INVALID, is_valid() is False.
    assert trace.get_current_span().get_span_context().is_valid is False

    event = sentry._stamp_otel_trace({}, {})

    assert "tags" not in event


def test_stamp_otel_trace_never_raises_on_malformed_event():
    # event is missing dict methods entirely -> setdefault would raise if
    # the try/except weren't there.
    result = sentry._stamp_otel_trace(None, {})  # type: ignore[arg-type]
    assert result is None
