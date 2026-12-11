"""_BaggageSpanEnrichor — copies selected baggage keys onto every span that
starts, which is what lets namespace/user ride a whole browser-to-API trace
without every handler setting span attributes by hand (see telemetry.py).
"""

from __future__ import annotations

import pytest
from opentelemetry import baggage, context
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from shared.observability.telemetry_setup import _BaggageSpanEnrichor

pytestmark = pytest.mark.unit


@pytest.fixture
def traced():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(_BaggageSpanEnrichor())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    yield provider.get_tracer("test"), exporter
    provider.shutdown()


def _start_span_with_baggage(tracer, **items):
    ctx = context.get_current()
    for key, value in items.items():
        ctx = baggage.set_baggage(key, value, context=ctx)
    token = context.attach(ctx)
    try:
        with tracer.start_as_current_span("test-span"):
            pass
    finally:
        context.detach(token)


def test_known_baggage_keys_land_on_the_span(traced):
    tracer, exporter = traced
    _start_span_with_baggage(tracer, namespace="demo-ns", user="demo-user", run_id="42")

    attrs = dict(exporter.get_finished_spans()[0].attributes)

    assert attrs["namespace"] == "demo-ns"
    assert attrs["user"] == "demo-user"
    assert attrs["run_id"] == "42"


def test_absent_baggage_keys_are_not_fabricated(traced):
    tracer, exporter = traced
    _start_span_with_baggage(tracer, namespace="demo-ns")  # user, run_id unset

    attrs = dict(exporter.get_finished_spans()[0].attributes)

    assert attrs["namespace"] == "demo-ns"
    assert "user" not in attrs
    assert "run_id" not in attrs


def test_unrelated_baggage_keys_are_not_copied(traced):
    """Only namespace/user/run_id are promoted — arbitrary baggage isn't."""
    tracer, exporter = traced
    _start_span_with_baggage(tracer, namespace="demo-ns", some_other_key="leaked?")

    attrs = dict(exporter.get_finished_spans()[0].attributes)

    assert "some_other_key" not in attrs


def test_no_baggage_at_all_produces_no_extra_attributes(traced):
    tracer, exporter = traced
    with tracer.start_as_current_span("test-span"):
        pass

    attrs = dict(exporter.get_finished_spans()[0].attributes)

    assert attrs == {}
