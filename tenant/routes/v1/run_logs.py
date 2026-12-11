"""
Run log routes for tenant API: live/DB log tail and full log download.
"""

from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from sqlalchemy.orm import defer, load_only

from shared.cache.client import get_redis
from shared.database.session import get_db_session
from shared.observability.logging import get_logger
from tenant.models.Run import Run
from tenant.schemas.runs import RunLogsOut
from tenant.services.playbook_runner import PlaybookRunner
from tenant.services.run_log_archive import (
    LIVE_LOG_BYTES,
    has_archive,
    iter_archive,
    iter_legacy,
    live_tail,
    run_tail,
)
from tenant.services.run_log_download import LogDownloadResponse
from tenant.services.run_log_events import run_log_event_stream
from tenant.services.run_state import run_log_key, run_log_source_key, run_status_key
from tenant.utils.auth_context import NamespaceAuth

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/runs", tags=["runs"])


def _lookup_termination_reason(namespace: str, name: str) -> str | None:
    """Read just the termination reason for a run. None when it has none."""
    try:
        for db in get_db_session(namespace):
            run = (
                db.query(Run)
                .options(load_only(Run.termination_reason))
                .filter_by(name=name)
                .first()
            )
            return run.termination_reason if run else None
    except Exception as e:  # noqa: BLE001
        logger.warning("run_logs.could_not_read_termination_reason", name=name, error=e)
    return None


def _run_status(namespace: str, name: str) -> str | None:
    """The run's status: the live one while Redis has it, else the DB's; None if no run."""
    try:
        live = get_redis().get(run_status_key(namespace, name))
        if live:
            return live.decode()  # type: ignore[union-attr]
    except Exception as e:  # noqa: BLE001 -- Redis down: the DB answers
        logger.warning("run_logs.live_status_unavailable", name=name, error=str(e))
    for db in get_db_session(namespace):
        run = db.query(Run).options(load_only(Run.status)).filter_by(name=name).first()
        return run.status if run else None
    return None


@router.get("/{name}/logs/events", response_class=EventSourceResponse)
async def get_run_log_events(name: str, ctx: NamespaceAuth) -> AsyncIterator[ServerSentEvent]:
    """Stream a signal each time the run's live log or status changes.

    Each event's data is the run's status; the client refetches
    ``/logs``. The first event is the current status, and the stream ends
    after a terminal one (or at once, with ``missing``, for an unknown run).
    Must be an async generator for FastAPI's SSE (see ``/topology/events``).
    """
    async for event in run_log_event_stream(
        ctx.namespace, name, lambda: _run_status(ctx.namespace, name)
    ):
        yield event


@router.get("/{name}/logs", response_model=RunLogsOut)
def get_run_logs(
    name: str,
    ctx: NamespaceAuth,
):
    """
    Return the latest logs for a run.

    While the job is active the logs are served from the Redis buffer written by
    the background log-streaming task (fast, DB-free). Once the job finishes and
    the Redis key expires the endpoint falls back to the persisted stackTrace in
    the relational database.

    Response shape:
        {
            "logs": "<bounded UTF-8 log tail>",
            "truncated": true | false,
            "status": "<run status>",
            "source": "live" | "db",
            "log_source": "container" | "cluster" | "db",
            "termination_reason": "<code>" | None
        }

    `termination_reason` says why an abnormal ending happened (see
    tenant.services.run_termination). NULL means the run ended normally, is
    still going, or predates the column.
    """
    try:
        redis = get_redis()
        key = run_log_key(ctx.namespace, name)
        cached_logs = redis.getrange(key, -LIVE_LOG_BYTES, -1) if redis.exists(key) else None
        cached_truncated = (
            redis.strlen(key) > LIVE_LOG_BYTES  # type: ignore[operator]
            or redis.get(f"tauto:run_log_truncated:{ctx.namespace}:{name}") == b"1"
        )
        cached_status = redis.get(run_status_key(ctx.namespace, name))
        cached_source = redis.get(run_log_source_key(ctx.namespace, name))
    except Exception as e:  # noqa: BLE001
        logger.warning("run_logs.redis_unavailable_when_fetching_logs", name=name, error=e)
        cached_logs = None
        cached_status = None
        cached_source = None
        cached_truncated = False

    if cached_logs is not None:
        live_status = cached_status.decode("utf-8") if cached_status else "unknown"  # type: ignore[union-attr]
        logs, clipped = live_tail(cached_logs.decode("utf-8", errors="ignore"))  # type: ignore[union-attr]
        return {
            "logs": logs,
            "truncated": cached_truncated or clipped,
            "status": live_status,
            "source": "live",
            "log_source": cached_source.decode("utf-8") if cached_source else "db",  # type: ignore[union-attr]
            # The reason is only ever written to the database. Reading it here
            # costs one query on the single poll that first observes a terminal
            # status — the client stops polling right after — and is what lets
            # the UI explain the ending without a full page refresh.
            "termination_reason": (
                _lookup_termination_reason(ctx.namespace, name)
                if PlaybookRunner._is_terminal_status(live_status)
                else None
            ),
        }

    # Fall back to the database (run completed & Redis key expired, or Redis down)
    for db in get_db_session(ctx.namespace):
        run = db.query(Run).options(defer(Run.stackTrace)).filter_by(name=name).first()
        if not run:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Run not found",
            )
        logs, truncated = run_tail(db, run.id)
        return {
            "logs": logs,
            "truncated": truncated,
            "status": run.status,
            "source": "db",
            "log_source": "db",
            "termination_reason": run.termination_reason,
        }


@router.get("/{name}/logs/download")
def download_run_logs(name: str, ctx: NamespaceAuth):
    """Download authoritative output without buffering the full DB value."""
    for db in get_db_session(ctx.namespace):
        run = db.query(Run).options(load_only(Run.id)).filter_by(name=name).first()
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        run_id = run.id
        break

    def chunks():
        for session in get_db_session(ctx.namespace):
            if has_archive(session, run_id):
                yield from iter_archive(session, run_id)
            else:
                yield from iter_legacy(session, run_id)

    return LogDownloadResponse(chunks())
