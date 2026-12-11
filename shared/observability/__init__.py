"""
Observability package — structured logging and OpenTelemetry instrumentation.
"""

from shared.observability.logging import configure_logging, get_logger
from shared.observability.telemetry import (
    get_meter,
    get_tracer,
    init_telemetry,
    instrument_app,
    is_metrics_enabled,
    is_otlp_enabled,
)

__all__ = [
    "configure_logging",
    "get_logger",
    "get_meter",
    "get_tracer",
    "init_telemetry",
    "instrument_app",
    "is_metrics_enabled",
    "is_otlp_enabled",
]
