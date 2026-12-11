"""Close DB-backed download iterators even when the HTTP client disappears."""

import anyio
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse


class LogDownloadResponse(StreamingResponse):
    def __init__(self, chunks):
        self._chunks = chunks
        super().__init__(
            chunks,
            media_type="text/plain; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="run.log"',
                "Cache-Control": "no-store",
            },
        )

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(self._chunks.close)
