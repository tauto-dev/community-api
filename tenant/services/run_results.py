"""
Per-host run results and the commit a run used.

The ``tauto_facts`` callback's lines (see its docstring) also carry each host's
PLAY RECAP ``stats`` and, once per run, the cloned commit (``scm_revision``).
This module pulls those back out of the run log into ``run_host_results`` and
``runs.scm_revision``. Best-effort like host facts: a parse or write failure
is logged and never disturbs the run's status write.
"""

from __future__ import annotations

import base64
import binascii
import json
import re

from sqlalchemy.dialects.postgresql import insert as pg_insert

from shared.database.session import session_scope
from shared.observability.logging import get_logger

logger = get_logger(__name__)

_SENTINEL_RE = re.compile(r"TAUTO_HOST_FACTS ([A-Za-z0-9+/=]{8,})")
_SHA_RE = re.compile(r"^[0-9a-f]{7,64}$")
# Same caps as the callback: a hand-crafted line must not store more.
_MAX_CHANGED_TASKS = 50
_MAX_TASK_NAME = 200

# Ansible's summarize() key -> column
_STAT_COLUMNS = {
    "ok": "ok",
    "changed": "changed",
    "failures": "failed",
    "unreachable": "unreachable",
    "skipped": "skipped",
    "rescued": "rescued",
    "ignored": "ignored",
}


def _changed_tasks(value) -> list[str] | None:
    """The line's changed task names, or None when it has none (older runner)."""
    if not isinstance(value, list):
        return None
    names = [name[:_MAX_TASK_NAME] for name in value if isinstance(name, str)]
    return names[:_MAX_CHANGED_TASKS]


def parse_run_results(logs: str | None) -> tuple[dict[str, dict], str]:
    """Return ({host: {column: value}}, scm_revision) found in *logs*.

    Values are recap counts, plus ``changed_tasks`` when the runner sent it.
    Malformed lines are skipped; a host seen twice keeps its last line.
    """
    results: dict[str, dict] = {}
    revision = ""
    for blob in _SENTINEL_RE.findall(logs or ""):
        try:
            obj = json.loads(base64.b64decode(blob, validate=True))
        except (binascii.Error, ValueError):
            continue
        if not isinstance(obj, dict):
            continue
        sha = obj.get("scm_revision")
        if isinstance(sha, str) and _SHA_RE.fullmatch(sha):
            revision = sha
        host, stats = obj.get("host"), obj.get("stats")
        if isinstance(host, str) and host and isinstance(stats, dict):
            row: dict = {
                column: stats[key]
                for key, column in _STAT_COLUMNS.items()
                if isinstance(stats.get(key), int)
            }
            tasks = _changed_tasks(obj.get("changed_tasks"))
            if tasks is not None:
                row["changed_tasks"] = tasks
            results[host] = row
    return results, revision


def persist_run_results(namespace: str, run_id: int | None, run_name: str, logs: str | None) -> int:
    """Upsert this run's per-host results and commit; return hosts written."""
    if run_id is None:
        return 0
    results, revision = parse_run_results(logs)
    if not results and not revision:
        return 0
    try:
        from tenant.models.Run import Run
        from tenant.models.RunHostResult import RunHostResult

        with session_scope(namespace) as session:
            for host, counts in results.items():
                stmt = pg_insert(RunHostResult).values(run_id=run_id, host=host, **counts)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["run_id", "host"],
                    set_={column: getattr(stmt.excluded, column) for column in counts},
                )
                session.execute(stmt)
            if revision:
                session.query(Run).filter(Run.id == run_id).update(
                    {"scm_revision": revision}, synchronize_session=False
                )
            session.commit()
    except Exception:  # noqa: BLE001 — capture is non-critical, never block the run
        logger.warning("run_results.persist_failed", run=run_name, exc_info=True)
        return 0
    logger.info(
        "run_results.persisted", run=run_name, hosts=len(results), revision=revision or None
    )
    return len(results)
