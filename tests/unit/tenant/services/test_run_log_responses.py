from types import SimpleNamespace

import pytest

from tenant.models.Run import Run
from tenant.routes.v1 import run_logs, runs
from tenant.services.run_log_archive import LIVE_LOG_BYTES

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_database_log_response_and_detail_are_bounded(tenant_db, monkeypatch):
    text = "🙂" * 300_000
    run = Run(name="legacy", status="succeeded", stackTrace=text)
    tenant_db.add(run)
    tenant_db.commit()
    tenant_db.expire_all()
    monkeypatch.setattr(run_logs, "get_db_session", lambda _: iter([tenant_db]))
    monkeypatch.setattr(run_logs, "get_redis", lambda: (_ for _ in ()).throw(ConnectionError()))
    ctx = SimpleNamespace(namespace="tenant")
    response = run_logs.get_run_logs("legacy", ctx)
    assert response["truncated"] is True
    assert len(response["logs"].encode()) <= LIVE_LOG_BYTES
    detail = runs.get_run("legacy", ctx, tenant_db)
    assert detail["data"]["logs_truncated"] is True
    assert detail["data"]["stackTrace"] == response["logs"]


@pytest.mark.asyncio
async def test_download_streams_full_legacy_output(tenant_db, monkeypatch):
    text = "é" * 400_000
    run = Run(name="legacy", status="succeeded", stackTrace=text)
    tenant_db.add(run)
    tenant_db.commit()
    monkeypatch.setattr(run_logs, "get_db_session", lambda _: iter([tenant_db]))
    response = run_logs.download_run_logs("legacy", SimpleNamespace(namespace="tenant"))
    parts = [part async for part in response.body_iterator]
    assert "".join(parts) == text
    assert all(len(part.encode()) <= 65536 for part in parts)


@pytest.mark.asyncio
async def test_legacy_redis_values_are_range_read_not_fully_loaded(monkeypatch):
    text = ("é" * 400_000).encode()

    class Redis:
        def get(self, key):
            assert "run_logs:" not in key, "full legacy cache read is forbidden"
            return b"running" if "run_status:" in key else b"container"

        def exists(self, key):
            return True

        def strlen(self, key):
            return len(text)

        def getrange(self, key, start, end):
            return text[start:] if end == -1 else text[start : end + 1]

    monkeypatch.setattr(run_logs, "get_redis", Redis)
    response = run_logs.get_run_logs("large", SimpleNamespace(namespace="tenant"))
    assert response["truncated"]
    assert len(response["logs"].encode()) <= LIVE_LOG_BYTES


@pytest.mark.asyncio
async def test_disconnected_download_closes_its_database_generator():
    from starlette.requests import ClientDisconnect

    from tenant.services.run_log_download import LogDownloadResponse

    closed = []

    def chunks():
        try:
            yield "first"
            yield "second"
        finally:
            closed.append(True)

    response = LogDownloadResponse(chunks())

    async def send(message):
        if message["type"] == "http.response.body":
            raise OSError("client disconnected")

    async def receive():
        return {"type": "http.disconnect"}

    with pytest.raises(ClientDisconnect):
        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
    assert closed == [True]
