"""Bounded log IO over durable tenant-DB chunks and legacy text columns."""

from collections.abc import Iterable, Iterator

from sqlalchemy import func, insert, literal, select, update

from tenant.models.Run import Run
from tenant.models.RunLogChunk import RunLogChunk as Chunk

LIVE_LOG_BYTES = 256 * 1024
LIVE_LOG_LINES = 2000
ARCHIVE_CHUNK_BYTES = 64 * 1024
CHUNK_CHARS = ARCHIVE_CHUNK_BYTES // 4


def live_tail(text: str) -> tuple[str, bool]:
    """Slice before encoding/splitting: even one huge Unicode line stays bounded."""
    candidate = text[-LIVE_LOG_BYTES:]
    candidate = candidate.encode("utf-8")[-LIVE_LOG_BYTES:].decode("utf-8", errors="ignore")
    lines = candidate.splitlines(keepends=True)
    tail = "".join(lines[-LIVE_LOG_LINES:])
    return tail, len(tail) < len(text)


def text_chunks(parts: Iterable[str]) -> Iterator[str]:
    pending = ""
    for part in parts:
        for offset in range(0, len(part), CHUNK_CHARS):
            pending += part[offset : offset + CHUNK_CHARS]
            while len(pending) >= CHUNK_CHARS:
                yield pending[:CHUNK_CHARS]
                pending = pending[CHUNK_CHARS:]
    if pending:
        yield pending


def _chunk_key(run_id, source, generation, position):
    return (
        Chunk.run_id == run_id,
        Chunk.source == source,
        Chunk.generation == generation,
        Chunk.position == position,
    )


def capture_source(session, run_id: int, source: str, stream_factory) -> None:
    """Capture an append-only source, retaining old generations on rotation.

    The caller locks the Run row for the entire capture transaction. Prefixes
    are compared in bounded chunks, so retries/adoption neither duplicate nor
    overwrite history. A replaced/rotated source starts a retained generation.
    Failure rolls back the transaction, leaving the previous archive intact.
    """
    generation = session.scalar(
        select(func.max(Chunk.generation)).where(Chunk.run_id == run_id, Chunk.source == source)
    )
    generation = generation if generation is not None else 0
    for position, content in enumerate(text_chunks(stream_factory())):
        key = _chunk_key(run_id, source, generation, position)
        previous = session.scalar(select(Chunk.content).where(*key))
        if previous == content:
            continue
        if previous is not None and not content.startswith(previous):
            session.execute(
                insert(Chunk).from_select(
                    ["run_id", "source", "generation", "position", "content"],
                    select(
                        Chunk.run_id,
                        Chunk.source,
                        literal(generation + 1),
                        Chunk.position,
                        Chunk.content,
                    ).where(
                        Chunk.run_id == run_id,
                        Chunk.source == source,
                        Chunk.generation == generation,
                        Chunk.position < position,
                    ),
                )
            )
            generation += 1
            key = _chunk_key(run_id, source, generation, position)
            previous = None
        if previous is None:
            session.execute(
                insert(Chunk).values(
                    run_id=run_id,
                    source=source,
                    generation=generation,
                    position=position,
                    content=content,
                )
            )
        else:
            session.execute(update(Chunk).where(*key).values(content=content))


def has_archive(session, run_id: int) -> bool:
    return session.scalar(select(Chunk.id).where(Chunk.run_id == run_id).limit(1)) is not None


def ensure_legacy_archive(session, run_id: int) -> None:
    exists = session.scalar(
        select(Chunk.id).where(Chunk.run_id == run_id, Chunk.source == "0-legacy").limit(1)
    )
    if exists is None:
        capture_source(session, run_id, "0-legacy", lambda: iter_legacy(session, run_id))


# One header per group, not per source: every cluster event / notice is its own
# source, and a header per source printed "Cluster events:" before every line.
_GROUPED = ("2-event:", "3-notice:", "4-outcome:")


def _group(source: str | None) -> str | None:
    if source is None:
        return None
    return next((prefix for prefix in _GROUPED if source.startswith(prefix)), source)


def _header(source: str) -> str:
    if source == "0-legacy":
        return "[Previously persisted output]\n"
    if source.startswith("0-vpn:"):
        return f"[VPN Sidecar — {source.split(':', 1)[1]}]\n"
    if source.startswith("2-event:"):
        return "\n\nCluster events:\n"
    if source.startswith(("3-notice:", "4-outcome:")):
        return "\n\n"
    return ""


def _footer(source: str) -> str:
    return "\n[/VPN Sidecar]\n\n" if source.startswith("0-vpn:") else ""


def iter_archive(session, run_id: int) -> Iterator[str]:
    """Keyset pagination prevents driver pre-buffering or ORM identity growth."""
    watermark = session.scalar(select(func.max(Chunk.id)).where(Chunk.run_id == run_id))
    if watermark is None:
        return
    previous_key = None
    previous_source = None
    while True:
        query = select(Chunk.source, Chunk.generation, Chunk.position, Chunk.content).where(
            Chunk.run_id == run_id, Chunk.id <= watermark, ~Chunk.source.startswith("9-")
        )
        if previous_key is not None:
            from sqlalchemy import tuple_

            query = query.where(
                tuple_(Chunk.source, Chunk.generation, Chunk.position) > previous_key
            )
        row = session.execute(
            query.order_by(Chunk.source, Chunk.generation, Chunk.position).limit(1)
        ).first()
        if row is None:
            break
        source, generation, position, content = row
        if _group(source) != _group(previous_source):
            if previous_source:
                yield _footer(previous_source)
            yield _header(source)
        if generation and position == 0:
            yield "\n[Log source restarted or rotated; earlier captured output retained]\n"
        yield content
        previous_key = (source, generation, position)
        previous_source = source
    if previous_source:
        yield _footer(previous_source)


def archive_tail(session, run_id: int) -> tuple[str, bool]:
    from sqlalchemy import tuple_

    tail = ""
    previous_key = None
    previous_source = None
    while True:
        query = select(Chunk.source, Chunk.generation, Chunk.position, Chunk.content).where(
            Chunk.run_id == run_id, ~Chunk.source.startswith("9-")
        )
        if previous_key is not None:
            query = query.where(
                tuple_(Chunk.source, Chunk.generation, Chunk.position) < previous_key
            )
        row = session.execute(
            query.order_by(
                Chunk.source.desc(), Chunk.generation.desc(), Chunk.position.desc()
            ).limit(1)
        ).first()
        if row is None:
            # Reached the very start: the earliest group's header goes on top.
            return live_tail(_header(previous_source) + tail) if previous_source else (tail, False)
        source, generation, position, content = row
        if _group(source) != _group(previous_source):
            # Reading backwards, a new group means the previous one was read
            # down to its first row — its header goes in front of it, once.
            if previous_source:
                tail = _header(previous_source) + tail
            tail = _footer(source) + tail
        prefix = ""
        if generation and position == 0:
            prefix += "\n[Log source restarted or rotated; earlier captured output retained]\n"
        tail, truncated = live_tail(prefix + content + tail)
        if truncated:
            return tail, True
        previous_key = (source, generation, position)
        previous_source = source


def iter_legacy(session, run_id: int) -> Iterator[str]:
    offset = 1
    length = session.scalar(select(func.length(Run.stackTrace)).where(Run.id == run_id)) or 0
    while offset <= length:
        chunk = session.scalar(
            select(
                func.substr(Run.stackTrace, offset, min(CHUNK_CHARS, length - offset + 1))
            ).where(Run.id == run_id)
        )
        if not chunk:
            break
        yield chunk
        offset += len(chunk)


def legacy_tail(session, run_id: int) -> tuple[str, bool]:
    length = func.length(Run.stackTrace)
    # SQL character windows are capped first, then the UTF-8 byte budget applies.
    start = func.greatest(length - LIVE_LOG_BYTES, 0) + 1
    if session.get_bind().dialect.name == "sqlite":
        start = func.max(length - LIVE_LOG_BYTES, 0) + 1
    row = session.execute(
        select(func.substr(Run.stackTrace, start, LIVE_LOG_BYTES), length).where(Run.id == run_id)
    ).one()
    tail, clipped = live_tail(row[0] or "")
    return tail, clipped or (row[1] or 0) > len(tail)


def run_tail(session, run_id: int) -> tuple[str, bool]:
    if has_archive(session, run_id):
        return archive_tail(session, run_id)
    return legacy_tail(session, run_id)
