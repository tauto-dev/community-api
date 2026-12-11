"""
Request lifecycle logging middleware for FastAPI.

Provides:
- Automatic X-Request-ID generation/propagation
- Structured request.started / request.completed / request.failed events
- Duration tracking
- Context binding via structlog contextvars

Implemented as **pure ASGI** middleware, not ``BaseHTTPMiddleware``. The latter
routes the downstream response through an anyio memory stream and cannot pass a
long-lived streaming response (SSE) through without buffering it or cancelling
the producer mid-stream. This class only wraps ``send`` to observe the response
start, so body chunks flow straight to the client.
"""

from __future__ import annotations

import re
import time
import uuid

import structlog
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from shared.observability.logging import get_logger

logger = get_logger(__name__)

_SKIP_LOG_PATHS: frozenset[str] = frozenset({"/health", "/ready", "/live", "/metrics"})

_REQUEST_ID_HEADER = "x-request-id"
_TRACEPARENT_HEADER = "traceparent"
_TRACE_ID_RESPONSE_HEADER = "x-trace-id"
_USER_AGENT_MAX_LEN = 200

# Query parameters whose value is a credential: the SSO gate ticket, OAuth
# state and code, restore and invitation tokens. Logs and telemetry keep the
# key and mask the value.
_SENSITIVE_QUERY_RE = re.compile(
    r"(?i)(^|&)(ticket|state|code|token|access_token|id_token|refresh_token|password|secret)=[^&]*"
)


def redact_query_string(query_string: str) -> str:
    """Mask credential-bearing values in a raw query string, keeping its shape."""
    return _SENSITIVE_QUERY_RE.sub(r"\1\2=***", query_string)


class RequestLoggingMiddleware:
    """Pure-ASGI middleware that logs structured request lifecycle events.

    For every inbound HTTP request the middleware:

    1. Generates (or propagates) an ``X-Request-ID``.
    2. Binds request metadata to *structlog* context-vars so that all log
       lines emitted during request handling carry correlation data.
    3. Emits ``request.started`` and ``request.completed`` (or
       ``request.failed``) events with timing information.
    4. Echoes the request ID back on the response via the
       ``X-Request-ID`` header.

    Health / readiness / liveness / metrics endpoints are excluded from
    logging to avoid noise, but still receive a request ID.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}

        # ------------------------------------------------------------------
        # 1. W3C traceparent — extract trace_id / parent_span_id when present
        # ------------------------------------------------------------------
        traceparent_header = headers.get(_TRACEPARENT_HEADER)
        trace_id_from_header: str | None = None
        parent_span_id_from_header: str | None = None
        if traceparent_header:
            # Format: 00-{traceId}-{parentSpanId}-{flags}
            parts = traceparent_header.split("-")
            if len(parts) == 4 and len(parts[1]) == 32 and len(parts[2]) == 16:
                trace_id_from_header = parts[1]
                parent_span_id_from_header = parts[2]

        # Request ID — prefer alignment with trace_id for Grafana correlation
        request_id: str = (
            headers.get(_REQUEST_ID_HEADER)
            or (trace_id_from_header[:16] if trace_id_from_header else None)
            or uuid.uuid4().hex[:16]
        )

        # ------------------------------------------------------------------
        # 2. Derive request metadata
        # ------------------------------------------------------------------
        method: str = scope["method"]
        path: str = scope["path"]
        client = scope.get("client")
        client_ip: str = client[0] if client else "unknown"
        user_agent: str = headers.get("user-agent", "")[:_USER_AGENT_MAX_LEN]
        raw_qs = scope.get("query_string", b"")
        query_string: str = redact_query_string(raw_qs.decode("latin-1")) if raw_qs else ""

        skip_logging: bool = path in _SKIP_LOG_PATHS
        state: dict[str, int] = {"status": 500}

        async def wrapped_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                state["status"] = message["status"]
                raw_headers = list(message.get("headers", []))
                raw_headers.append(
                    (_REQUEST_ID_HEADER.encode("latin-1"), request_id.encode("latin-1"))
                )
                if trace_id_from_header:
                    raw_headers.append(
                        (
                            _TRACE_ID_RESPONSE_HEADER.encode("latin-1"),
                            trace_id_from_header.encode("latin-1"),
                        )
                    )
                message = {**message, "headers": raw_headers}
            await send(message)

        try:
            # --------------------------------------------------------------
            # 3. Bind structlog context-vars for the request scope
            # --------------------------------------------------------------
            structlog.contextvars.clear_contextvars()
            ctx: dict[str, str] = {
                "request_id": request_id,
                "method": method,
                "path": path,
                "client_ip": client_ip,
                "user_agent": user_agent,
            }
            if trace_id_from_header:
                ctx["trace_id"] = trace_id_from_header
            if parent_span_id_from_header:
                ctx["parent_span_id"] = parent_span_id_from_header
            structlog.contextvars.bind_contextvars(**ctx)

            # --------------------------------------------------------------
            # 4. Log request.started
            # --------------------------------------------------------------
            if not skip_logging:
                started_extra: dict[str, str] = {}
                if query_string:
                    started_extra["query_string"] = query_string
                logger.info(
                    "request.started",
                    method=method,
                    path=path,
                    client_ip=client_ip,
                    **started_extra,
                )

            # --------------------------------------------------------------
            # 5. Invoke the downstream app
            # --------------------------------------------------------------
            start_time = time.perf_counter()
            try:
                await self.app(scope, receive, wrapped_send)
            except Exception:
                duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
                if not skip_logging:
                    logger.error("request.failed", duration_ms=duration_ms, exc_info=True)
                raise

            duration_ms = round((time.perf_counter() - start_time) * 1000, 2)

            # --------------------------------------------------------------
            # 6. Log request.completed with a level derived from the status
            # --------------------------------------------------------------
            if not skip_logging:
                status_code = state["status"]
                if status_code >= 500:
                    log = logger.error
                elif status_code >= 400:
                    log = logger.warning
                else:
                    log = logger.info
                log("request.completed", status_code=status_code, duration_ms=duration_ms)
        finally:
            # Always clear context-vars to prevent leaking across requests.
            structlog.contextvars.clear_contextvars()
