"""
Centralized structured logging for Tauto API services.

Provides production-grade structured logging with:
- JSON output for production, pretty console output for development
- Automatic OpenTelemetry trace/span correlation
- Sensitive field redaction (passwords, tokens, secrets)
- stdlib logging integration so third-party libs emit structured logs
- Async-safe context variable propagation

Usage:
    from shared.observability.logging import configure_logging, get_logger

    configure_logging("tauto-root")  # once at startup
    logger = get_logger(__name__)     # in each module
    logger.info("user.login", username=username, ip=client_ip)
"""

from __future__ import annotations

import logging
import os
import re
import sys
from typing import Any

import structlog

from shared.env import deployment_label

# ---------------------------------------------------------------------------
# Module-level state — set once by configure_logging()
# ---------------------------------------------------------------------------

_configured: bool = False

_service_name: str = ""
_service_version: str = ""
_deployment_env: str = ""

# Keys whose values must never appear in logs.
SENSITIVE_PATTERNS: re.Pattern[str] = re.compile(
    r"(password|secret|token|authorization|cookie|credential"
    r"|api_key|private_key|ssn|credit_card)",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Custom structlog processors
# ---------------------------------------------------------------------------


def _add_service_info(
    logger: Any,
    method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    """Inject service identity fields into every log event."""
    event_dict["service"] = _service_name
    event_dict["version"] = _service_version
    event_dict["environment"] = _deployment_env
    return event_dict


def _redact_sensitive(
    logger: Any,
    method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    """Replace values of sensitive keys with ``[REDACTED]``.

    Only top-level string values are redacted; nested dicts and the ``event``
    key itself are left untouched so log messages remain readable.
    """
    for key in event_dict:
        if key == "event":
            continue
        if isinstance(event_dict[key], str) and SENSITIVE_PATTERNS.search(key):
            event_dict[key] = "[REDACTED]"
    return event_dict


def _add_otel_context(
    logger: Any,
    method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    """Attach OpenTelemetry trace & span IDs when a span is active.

    The import is deferred to avoid circular dependencies with
    ``shared.observability.telemetry`` and to gracefully degrade when OTel is not installed.
    """
    try:
        from opentelemetry import trace  # noqa: WPS433 — lazy import

        span = trace.get_current_span()
        if span is not None and span.is_recording():
            ctx = span.get_span_context()
            event_dict["trace_id"] = format(ctx.trace_id, "032x")
            event_dict["span_id"] = format(ctx.span_id, "016x")
    except Exception:  # noqa: BLE001 — intentionally broad
        pass
    return event_dict


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

_VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


def configure_logging(service_name: str) -> None:
    """Bootstrap structured logging for the entire process.

    Safe to call multiple times — only the first invocation takes effect.

    Parameters
    ----------
    service_name:
        Identifier embedded in every log line (e.g. ``"tauto-root"``).

    Environment variables
    ---------------------
    ``LOG_LEVEL``
        Root log level. Default ``"INFO"``.
    ``LOG_FORMAT``
        ``"json"`` or ``"pretty"``. Auto-detected from ``DEPLOYMENT_ENV`` when
        absent (``"pretty"`` for development, ``"json"`` otherwise).
    ``DEPLOYMENT_ENV``
        ``"development"`` | ``"staging"`` | ``"production"``. Default
        ``"development"``.
    ``APP_VERSION``
        Semantic version stamped on every event. Default ``"0.1.0"``.
    """
    global _configured, _service_name, _service_version, _deployment_env  # noqa: PLW0603

    if _configured:
        return

    # ── Read environment ──────────────────────────────────────────────
    log_level_raw = os.environ.get("LOG_LEVEL", "INFO").upper()
    log_level = log_level_raw if log_level_raw in _VALID_LOG_LEVELS else "INFO"

    deployment_env = deployment_label()
    app_version = os.environ.get("APP_VERSION", "0.1.0")

    log_format = os.environ.get("LOG_FORMAT", "").lower()
    if log_format not in ("json", "pretty"):
        log_format = "pretty" if deployment_env == "development" else "json"

    # Persist for the service-info processor
    _service_name = service_name
    _service_version = app_version
    _deployment_env = deployment_env

    # ── Shared processor chain ────────────────────────────────────────
    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
        _add_service_info,
        _redact_sensitive,
        _add_otel_context,
        structlog.processors.StackInfoRenderer(),
    ]

    renderer: Any
    if log_format == "pretty":
        # No locals: they can hold decrypted credentials and dump whole
        # sessions/log blobs; 20 frames is plenty to find the failing call.
        renderer = structlog.dev.ConsoleRenderer(
            pad_level=False,
            pad_event_to=0,
            exception_formatter=structlog.dev.RichTracebackFormatter(
                show_locals=False, max_frames=20
            ),
        )
    else:
        shared_processors.append(structlog.processors.format_exc_info)
        renderer = structlog.processors.JSONRenderer()

    # ── Configure structlog ───────────────────────────────────────────
    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    # ── Configure stdlib root logger ──────────────────────────────────
    formatter = structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
        foreign_pre_chain=shared_processors,
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(log_level)

    # ── Silence noisy third-party loggers ─────────────────────────────
    noisy_loggers = ["kubernetes.client.rest", "urllib3"]
    if log_level != "DEBUG":
        noisy_loggers.append("uvicorn.access")

    for name in noisy_loggers:
        logging.getLogger(name).setLevel(logging.WARNING)

    _configured = True


def get_logger(name: str = __name__) -> structlog.stdlib.BoundLogger:
    """Return a structlog bound logger.

    Drop-in replacement for ``logging.getLogger()`` — use this everywhere
    instead of the stdlib call.

    Parameters
    ----------
    name:
        Logger name, conventionally ``__name__`` of the calling module.
    """
    return structlog.get_logger(name)
