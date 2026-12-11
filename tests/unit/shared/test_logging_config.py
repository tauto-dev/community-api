import logging
import warnings

import pytest
import structlog

from shared.observability import logging as logging_module

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def reset_logging_configuration():
    previous_structlog = structlog.get_config()
    root_logger = logging.getLogger()
    previous_handlers = root_logger.handlers[:]
    previous_level = root_logger.level
    previous_configured = logging_module._configured
    logging_module._configured = False
    yield
    structlog.configure(**previous_structlog)
    root_logger.handlers = previous_handlers
    root_logger.setLevel(previous_level)
    logging_module._configured = previous_configured


def test_pretty_logging_avoids_deprecated_options_and_preformatted_exceptions(monkeypatch):
    monkeypatch.setenv("LOG_FORMAT", "pretty")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        logging_module.configure_logging("test")

    processors = structlog.get_config()["processors"]
    assert structlog.processors.format_exc_info not in processors
    assert not [warning for warning in caught if issubclass(warning.category, DeprecationWarning)]


def test_json_logging_keeps_machine_readable_exception_formatting(monkeypatch):
    monkeypatch.setenv("LOG_FORMAT", "json")

    logging_module.configure_logging("test")

    assert structlog.processors.format_exc_info in structlog.get_config()["processors"]


def test_otel_log_export_drops_structlog_meta_without_touching_the_original():
    from shared.observability.telemetry_setup import _without_structlog_meta

    record = logging.makeLogRecord({"msg": "event", "_logger": object(), "_name": "info"})

    exported = _without_structlog_meta(record)

    assert not hasattr(exported, "_logger") and not hasattr(exported, "_name")
    assert (
        record._logger is not None and record._name == "info"
    )  # stdout formatter still needs them


def test_pretty_tracebacks_never_dump_local_variables(monkeypatch):
    """Locals can hold decrypted credentials, sessions and whole log blobs."""
    monkeypatch.setenv("LOG_FORMAT", "pretty")

    logging_module.configure_logging("test")

    handler = logging.getLogger().handlers[0]
    renderer = handler.formatter.processors[-1]
    assert renderer._exception_formatter.show_locals is False


def test_otel_log_export_is_encodable_and_keeps_the_traceback():
    """An exception object as a field made the OTLP encoder reject the whole
    batch, and pretty mode left ``exc_info=True`` with no traceback in Loki."""
    from opentelemetry.exporter.otlp.proto.common._internal import _encode_value

    from shared.observability.telemetry_setup import _without_structlog_meta

    try:
        raise ValueError("boom")
    except ValueError as exc:
        error = exc
        record = logging.makeLogRecord(
            {"msg": {"event": "run.failed", "error": error, "exc_info": True, "n": 3}}
        )
        exported = _without_structlog_meta(record)

    body = exported.msg
    assert body["error"] == "boom" and body["n"] == 3
    assert "exc_info" not in body and "ValueError: boom" in body["exception"]
    _encode_value(body)  # raises "Invalid type" for non-primitive values
    assert record.msg["error"] is error  # stdout keeps the original
