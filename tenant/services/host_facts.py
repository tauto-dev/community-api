"""
Host fact capture.

The ``tauto_facts`` Ansible callback plugin (baked into the runner image) prints
one line per host at the end of a run::

    TAUTO_HOST_FACTS <base64(json)>      json = {"host": str, "facts": {...}}

``facts`` is already trimmed to a safe whitelist by the plugin — never contains
``ansible_env`` or credential material. This module pulls those lines back out of
the persisted run log and upserts a latest-snapshot row per host into
``host_facts``. Best-effort: a parse or write failure must never disturb the run's
status write (see ``persist_run_state``).
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.dialects.postgresql import insert as pg_insert

from shared.database.session import session_scope
from shared.env import env_int
from shared.observability.logging import get_logger
from tenant.services.os_eol import eol_for

logger = get_logger(__name__)

# The fact keys the callback plugin is allowed to emit. Kept here too so the
# contract lives next to the code that consumes it. Anything not on this list —
# ``ansible_env`` and friends above all — must never reach a sentinel line.
FACT_WHITELIST: tuple[str, ...] = (
    "distribution",
    "distribution_version",
    "distribution_major_version",
    "distribution_release",
    "os_family",
    "kernel",
    "architecture",
    "fqdn",
    "hostname",
    "uptime_seconds",
    "pkg_mgr",
    "service_mgr",
    "virtualization_type",
    "python_version",
    "default_ipv4",
    "tailscale0",
)

# HostFact columns refreshed on every capture (everything except the identity
# key ``host_name``).
_MUTABLE_COLUMNS: tuple[str, ...] = (
    "host_id",
    "facts",
    "os_name",
    "os_version",
    "os_family",
    "kernel",
    "arch",
    "uptime_seconds",
    "tailscale_ip",
    "eol_status",
    "eol_date",
    "last_run_id",
    "last_run_name",
    "gathered_at",
)

# Facts that change on every gather and say nothing about the host's state:
# a history row for each would bury the changes that matter.
_VOLATILE_FACTS = frozenset({"uptime_seconds"})

# The token plus a run of base64 chars. Anchored loosely on purpose: k8s adds an
# RFC3339 timestamp prefix and Ansible may add colour codes before the token.
_SENTINEL_RE = re.compile(r"TAUTO_HOST_FACTS ([A-Za-z0-9+/=]{8,})")


@dataclass(frozen=True)
class HostFactsPayload:
    host: str
    facts: dict


def parse_host_facts(logs: str | None) -> list[HostFactsPayload]:
    """Extract every well-formed host-facts sentinel from a run log.

    Malformed lines (bad base64, bad JSON, wrong shape) are skipped silently —
    a corrupted line in a 10k-line log is not worth failing a run over. When a
    host appears more than once the last occurrence wins.
    """
    if not logs:
        return []

    by_host: dict[str, HostFactsPayload] = {}
    for blob in _SENTINEL_RE.findall(logs):
        try:
            decoded = base64.b64decode(blob, validate=True)
            obj = json.loads(decoded)
        except (binascii.Error, ValueError):
            continue
        if not isinstance(obj, dict):
            continue
        host = obj.get("host")
        facts = obj.get("facts")
        # Empty facts = the play skipped gather_facts (the line only carries
        # recap stats, see run_results): keep the host's previous snapshot.
        if not isinstance(host, str) or not host or not isinstance(facts, dict) or not facts:
            continue
        by_host[host] = HostFactsPayload(host=host, facts=facts)

    return list(by_host.values())


def strip_host_fact_lines(logs: str | None) -> str:
    """Drop every ``TAUTO_HOST_FACTS`` line from a run log.

    The sentinel is a machine channel, not something a user should see in their
    playbook output. Call this only after ``parse_host_facts`` has consumed it.
    """
    if not logs:
        return logs or ""
    return "\n".join(line for line in logs.splitlines() if "TAUTO_HOST_FACTS " not in line)


def _nested(facts: dict, *path: str):
    node: object = facts
    for key in path:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def derive_fact_columns(facts: dict, *, today: date | None = None) -> dict:
    """Flatten the ansible fact dict into ``host_facts`` column values.

    Missing facts map to ``None``; the EOL check degrades to ``"unknown"`` rather
    than guessing.
    """
    dist = facts.get("distribution") or None
    version = facts.get("distribution_version") or None
    major = facts.get("distribution_major_version") or None
    status, eol_date = eol_for(dist, version, major, today=today)

    uptime = facts.get("uptime_seconds")
    return {
        "os_name": dist,
        "os_version": version,
        "os_family": facts.get("os_family") or None,
        "kernel": facts.get("kernel") or None,
        "arch": facts.get("architecture") or None,
        "uptime_seconds": uptime if isinstance(uptime, int) else None,
        "tailscale_ip": _nested(facts, "tailscale0", "ipv4", "address"),
        "eol_status": status,
        "eol_date": eol_date,
    }


def fact_changes(before: dict | None, after: dict) -> list[dict] | None:
    """What moved between two snapshots, or None when nothing worth keeping did.

    ``[]`` means a first capture (no *before*): recorded as the starting point.
    """
    if before is None:
        return []
    changes = [
        {"key": key, "before": before.get(key), "after": after.get(key)}
        for key in sorted((before.keys() | after.keys()) - _VOLATILE_FACTS)
        if before.get(key) != after.get(key)
    ]
    return changes or None


def record_fact_history(
    session,
    host_name: str,
    host_id: int | None,
    before: dict | None,
    after: dict,
    run_id: int | None,
    run_name: str,
) -> bool:
    """Add a ``host_fact_history`` row when the facts changed; return whether
    one was due. Then drop the host's rows beyond ``HOST_FACT_HISTORY_KEEP``.

    Idempotent per (host, run): a second writer of the same run, on any
    replica, hits the unique key and inserts nothing.
    """
    from tenant.models.HostFactHistory import HostFactHistory

    changes = fact_changes(before, after)
    if changes is None:
        return False
    insert = sqlite.insert if session.get_bind().dialect.name == "sqlite" else postgresql.insert
    session.execute(
        insert(HostFactHistory)
        .values(
            host_name=host_name,
            host_id=host_id,
            facts=after,
            changes=changes,
            run_id=run_id,
            run_name=run_name,
            gathered_at=datetime.now(UTC),
        )
        .on_conflict_do_nothing(index_elements=["host_name", "run_id"])
    )
    newest = (
        select(HostFactHistory.id)
        .where(HostFactHistory.host_name == host_name)
        .order_by(HostFactHistory.id.desc())
        .limit(max(env_int("HOST_FACT_HISTORY_KEEP", 100), 1))
    )
    session.execute(
        delete(HostFactHistory).where(
            HostFactHistory.host_name == host_name, HostFactHistory.id.not_in(newest)
        )
    )
    return True


def persist_host_facts(
    namespace: str,
    run_id: int | None,
    run_name: str,
    logs: str | None,
) -> int:
    """Upsert a latest-snapshot ``host_facts`` row for every host in the run log,
    and add a ``host_fact_history`` row for each host whose facts changed.

    Returns the number of hosts written. Best-effort: any failure is logged and
    swallowed so a fact-capture problem can never block a run's status write.
    The upsert is a single ``INSERT ... ON CONFLICT`` so the monitor thread and
    the reconciler racing on the same host stay safe on any replica.
    """
    payloads = parse_host_facts(logs)
    if not payloads:
        return 0

    written = 0
    try:
        from sqlalchemy import or_

        from tenant.models.Host import Host
        from tenant.models.HostFact import HostFact

        with session_scope(namespace) as session:
            for payload in payloads:
                cols = derive_fact_columns(payload.facts)
                # Ansible's inventory_hostname is usually the target address
                # (10.13.13.1), not the friendly Host.name the UI keys on. Match
                # either, and store the snapshot under Host.name when we can so
                # the list merge and the detail lookup find it.
                inv_host = payload.host
                host = (
                    session.query(Host)
                    .filter(
                        or_(
                            Host.name == inv_host,
                            Host.hostname == inv_host,
                            Host.ip == inv_host,
                        )
                    )
                    .first()
                )
                host_name = host.name if host else inv_host
                previous = session.scalar(
                    select(HostFact.facts).where(HostFact.host_name == host_name)
                )
                record_fact_history(
                    session,
                    host_name,
                    host.id if host else None,
                    previous,
                    payload.facts,
                    run_id,
                    run_name,
                )
                values = {
                    "host_name": host_name,
                    "host_id": host.id if host else None,
                    "facts": payload.facts,
                    "last_run_id": run_id,
                    "last_run_name": run_name,
                    "gathered_at": datetime.now(UTC),
                    **cols,
                }
                stmt = pg_insert(HostFact).values(**values)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["host_name"],
                    set_={c: getattr(stmt.excluded, c) for c in _MUTABLE_COLUMNS},
                )
                session.execute(stmt)
                written += 1
            session.commit()
    except Exception:  # noqa: BLE001 — capture is non-critical, never block the run
        logger.warning("host_facts.persist_failed", run=run_name, exc_info=True)
        return 0

    logger.info("host_facts.persisted", run=run_name, hosts=written)
    return written
