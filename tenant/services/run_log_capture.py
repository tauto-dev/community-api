"""Streaming capture, metadata extraction, and durable event deduplication."""

import hashlib
from typing import Any

from kubernetes.client import ApiException
from sqlalchemy import func, select, update

from shared.database.session import session_scope
from shared.observability.logging import get_logger
from tenant.models.Run import Run
from tenant.models.RunLogChunk import RunLogChunk
from tenant.services.run_log_archive import (
    CHUNK_CHARS,
    LIVE_LOG_BYTES,
    capture_source,
    ensure_legacy_archive,
    text_chunks,
)

logger = get_logger(__name__)
FACT_MARKER = "TAUTO_HOST_FACTS "
# Inventory sync output, one base64 slice per line:
# "TAUTO_INVENTORY <8-digit seq> <slice>", then "TAUTO_INVENTORY END <count>".
INVENTORY_MARKER = "TAUTO_INVENTORY "


def _machine_source(line: str) -> str:
    """Archive source of a machine line; ``9-`` keeps it out of the human log."""
    start = line.find(INVENTORY_MARKER)
    if start < 0:
        return "9-facts:"
    seq = line[start + len(INVENTORY_MARKER) :].split(" ", 1)[0]
    # The seq leads the key so the slices sort in output order.
    return f"9-inventory:{seq[:16]}:"


def scan_metadata(parts):
    from tenant.services.run_log_parsing import (
        _parse_first_play_timestamp,
        _parse_playbook_duration,
        _playbook_started,
    )

    metadata: dict[str, Any] = {}
    overlap = ""
    for part in text_chunks(parts):
        scan = overlap + part
        if "playbook_started" not in metadata:
            metadata["playbook_started"] = False
        if _playbook_started(scan):
            metadata["playbook_started"] = True
        first = _parse_first_play_timestamp(scan)
        if first and "playbook_started_at" not in metadata:
            metadata["playbook_started_at"] = first
        duration = _parse_playbook_duration(scan, metadata.get("playbook_started_at"))
        if duration is not None:
            metadata["playbook_duration_seconds"] = duration
        overlap = scan[-512:]
    return metadata


def capture_event(session, run_id: int, line: str, *, source="2-event:") -> None:
    digest = hashlib.sha256(line.encode()).hexdigest()
    key = source + digest
    if source == "2-event:" and line.startswith("[") and "]" in line[:42]:
        # Event lines are "[<iso timestamp>] ...": leading with it makes the
        # archive's source order the events' time order, not hash order.
        key = f"{source}{line[1 : line.index(']')]}:{digest}"
    capture_source(session, run_id, key, lambda: iter([line + "\n"]))


def _visible_main(parts, session, run_id, metadata):
    """Do not buffer a whole line: arbitrary-length user output streams through.

    Machine lines are bounded independently of normal logs. The runner callback
    emits small whitelisted facts; malformed oversized machine payloads are
    discarded with a warning, never copied into the human-visible log.
    """
    from tenant.services.run_log_parsing import (
        _parse_first_play_timestamp,
        _parse_playbook_duration,
        _playbook_started,
    )

    pending = ""
    overlap = ""
    machine = False
    oversized = False
    for part in text_chunks(parts):
        scan = overlap + part
        if _playbook_started(scan):
            metadata["playbook_started"] = True
        first_play = _parse_first_play_timestamp(scan)
        if first_play and "playbook_started_at" not in metadata:
            metadata["playbook_started_at"] = first_play
        duration = _parse_playbook_duration(scan, metadata.get("playbook_started_at"))
        if duration is not None:
            metadata["playbook_duration_seconds"] = duration
        overlap = scan[-512:]
        for fragment in part.splitlines(keepends=True):
            pending += fragment
            machine = machine or FACT_MARKER in pending or INVENTORY_MARKER in pending
            ended = fragment.endswith(("\n", "\r"))
            if machine:
                if len(pending) > LIVE_LOG_BYTES:
                    pending = ""
                    oversized = True
                if ended:
                    if not oversized:
                        line = pending.rstrip("\r\n")
                        capture_event(session, run_id, line, source=_machine_source(line))
                    else:
                        logger.warning("run.facts_payload_too_large", run_id=run_id)
                    pending, machine, oversized = "", False, False
            elif ended:
                yield pending
                pending = ""
            elif len(pending) > CHUNK_CHARS:
                # Retain the token overlap, not the entire (possibly giant) line.
                keep = len(FACT_MARKER) - 1
                yield pending[:-keep]
                pending = pending[-keep:]
    if pending and not machine:
        yield pending
    elif pending and not oversized:
        capture_event(session, run_id, pending, source=_machine_source(pending))


def capture_main(session, run_id, stream_factory):
    metadata: dict[str, Any] = {}

    def visible():
        return _visible_main(stream_factory(), session, run_id, metadata)

    capture_source(session, run_id, "1-main", visible)
    if metadata:
        if "playbook_started_at" in metadata:
            metadata["playbook_started_at"] = func.coalesce(
                Run.playbook_started_at, metadata["playbook_started_at"]
            )
        session.execute(update(Run).where(Run.id == run_id).values(**metadata))


def capture_observation(namespace, job_name, kube, observation, vpn_container_name=None):
    """Serialize writers on the tenant Run row, not a process-local lock."""
    with session_scope(namespace) as session:
        run_id = session.scalar(
            select(Run.id).where(Run.name == job_name).with_for_update(key_share=True)
        )
        if run_id is None:
            return
        ensure_legacy_archive(session, run_id)
        # Only the individual event lines are archived. The pending-pod summary
        # (banner + reason + the same events) changed on every poll, so storing
        # it piled up repeated "Container did not start" blocks; its reason
        # reaches the output as the run's termination notice instead.
        for line in observation.event_lines:
            capture_event(session, run_id, line)
        if observation.pod_name:
            try:
                capture_main(
                    session,
                    run_id,
                    lambda: kube.iter_pod_log(
                        observation.pod_name,
                        namespace,
                        job_name,
                    ),
                )
            except ApiException as exc:
                if exc.status not in {400, 404}:
                    raise
                if exc.status == 404 and observation.log_source == "container" and observation.logs:
                    raise
            containers = [vpn_container_name] if vpn_container_name else []
            if not vpn_container_name:
                try:
                    pod = kube.v1.read_namespaced_pod(
                        observation.pod_name, namespace, _request_timeout=(5, 30)
                    )
                    containers = [
                        item.name for item in pod.spec.containers if item.name != job_name
                    ]
                except ApiException as exc:
                    if exc.status != 404:
                        raise
            for container in containers:
                try:
                    capture_source(
                        session,
                        run_id,
                        "0-vpn:" + container,
                        lambda container=container: kube.iter_pod_log(
                            observation.pod_name,
                            namespace,
                            container,
                        ),
                    )
                except ApiException as exc:
                    if exc.status not in {400, 404}:
                        raise
        session.commit()


def capture_event_for_run(namespace, job_name, line):
    with session_scope(namespace) as session:
        run_id = session.scalar(
            select(Run.id).where(Run.name == job_name).with_for_update(key_share=True)
        )
        if run_id is not None:
            ensure_legacy_archive(session, run_id)
            capture_event(session, run_id, line)
            session.commit()


def persist_archived_facts(namespace, run_id, job_name):
    from tenant.services.host_facts import persist_host_facts
    from tenant.services.run_results import persist_run_results

    with session_scope(namespace) as session:
        last_source = ""
        while True:
            source = session.scalar(
                select(RunLogChunk.source)
                .where(
                    RunLogChunk.run_id == run_id,
                    RunLogChunk.source.startswith("9-facts:"),
                    RunLogChunk.source > last_source,
                )
                .order_by(RunLogChunk.source)
                .limit(1)
            )
            if source is None:
                break
            last_source = source
            position = 0
            payload = ""
            while True:
                content = session.scalar(
                    select(RunLogChunk.content).where(
                        RunLogChunk.run_id == run_id,
                        RunLogChunk.source == source,
                        RunLogChunk.generation == 0,
                        RunLogChunk.position == position,
                    )
                )
                if content is None:
                    break
                payload += content
                position += 1
            persist_host_facts(namespace, run_id, job_name, payload)
            persist_run_results(namespace, run_id, job_name, payload)
    from tenant.services.inventory_sync import persist_synced_inventory

    persist_synced_inventory(namespace, run_id, job_name)
