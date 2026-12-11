"""RequestLoggingMiddleware — pure-ASGI, must not buffer streaming responses.

Regression: it used to be a BaseHTTPMiddleware, which buffered SSE / long-lived
streaming responses (the whole body arrived only after the generator finished),
breaking the topology events stream and making the frontend fall back to polling.
"""

from __future__ import annotations

import asyncio
import time

import pytest
from starlette.applications import Starlette
from starlette.responses import StreamingResponse
from starlette.routing import Route

from shared.middleware.logging_middleware import RequestLoggingMiddleware

pytestmark = pytest.mark.unit


def _app() -> Starlette:
    async def stream(_request):
        async def gen():
            for i in range(3):
                yield f"chunk-{i}\n".encode()
                await asyncio.sleep(0.2)

        return StreamingResponse(gen(), media_type="text/plain")

    app = Starlette(routes=[Route("/stream", stream)])
    app.add_middleware(RequestLoggingMiddleware)
    return app


async def _call(app, headers=None):
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "path": "/stream",
        "raw_path": b"/stream",
        "query_string": b"",
        "headers": headers or [(b"host", b"t")],
        "client": ("127.0.0.1", 5555),
        "scheme": "http",
        "server": ("t", 80),
    }

    async def receive():
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    t0 = time.monotonic()
    body_times: list[float] = []
    start_msg: dict = {}

    async def send(msg):
        if msg["type"] == "http.response.start":
            start_msg.update(msg)
        elif msg["type"] == "http.response.body" and msg.get("body"):
            body_times.append(time.monotonic() - t0)

    await asyncio.wait_for(app(scope, receive, send), timeout=10)
    return start_msg, body_times


@pytest.mark.asyncio
async def test_streaming_response_is_not_buffered():
    _start, body_times = await _call(_app())
    assert len(body_times) >= 3, f"expected >=3 body chunks, got {len(body_times)}"
    # First chunk must arrive immediately, not after the generator completes.
    assert body_times[0] < 0.15, f"first chunk at {body_times[0]:.2f}s — buffered"
    assert body_times[-1] - body_times[0] > 0.3, "chunks arrived together — buffered"


@pytest.mark.asyncio
async def test_request_id_generated_and_echoed():
    start_msg, _ = await _call(_app())
    hdrs = {k.decode(): v.decode() for k, v in start_msg["headers"]}
    assert hdrs.get("x-request-id")


@pytest.mark.asyncio
async def test_inbound_request_id_is_propagated():
    start_msg, _ = await _call(_app(), headers=[(b"host", b"t"), (b"x-request-id", b"abc123")])
    hdrs = {k.decode(): v.decode() for k, v in start_msg["headers"]}
    assert hdrs.get("x-request-id") == "abc123"
