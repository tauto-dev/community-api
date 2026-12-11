"""Run distribution (by play/status/target/user) and run flow (Sankey) aggregates."""

from sqlalchemy import func
from sqlalchemy.orm import Session

from tenant.models.Play import Play
from tenant.models.Run import Run
from tenant.services.statistics.common import parse_date

# Display labels of the two billing classes. A named external runner shows its
# own name instead; "External runner" only labels runs recorded without one.
TARGET_DISPLAY = {"tauto": "Managed cluster", "customer": "External runner"}


def _flow_source(source: str, display: dict[str, str]) -> str:
    """Sankey entry node: a generic target label, or "Runner <name>" — prefixed
    so a runner named like a play can never merge with that play's node."""
    if source in display:
        return display[source]
    return "Unknown" if source == "unknown" else f"Runner {source}"


def run_distribution(
    db: Session,
    *,
    group_by: str,
    from_date: str | None,
    to_date: str | None,
    runner: str | None = None,
) -> dict:
    start_date = parse_date(from_date)
    end_date = parse_date(to_date)

    base_filter = []
    if start_date:
        base_filter.append(func.date(Run.runnedAt) >= start_date)
    if end_date:
        base_filter.append(func.date(Run.runnedAt) <= end_date)
    if runner:
        base_filter.append(Run.runner_name == runner)

    if group_by == "play":
        label_col = Play.name.label("label")
        query = (
            db.query(
                label_col,
                func.count(Run.id).label("count"),
                func.coalesce(func.sum(Run.duration_seconds), 0).label("total_duration_seconds"),
            )
            .join(Play, Run.play_id == Play.id)
            .filter(*base_filter)
            .group_by(Play.name)
        )
    elif group_by == "status":
        label_col = Run.status.label("label")
        query = (
            db.query(
                label_col,
                func.count(Run.id).label("count"),
                func.coalesce(func.sum(Run.duration_seconds), 0).label("total_duration_seconds"),
            )
            .filter(*base_filter)
            .group_by(Run.status)
        )
    elif group_by == "target":
        # Each named external runner is its own slice; the managed cluster stays one.
        # Not named `runner`: that is the filter parameter above.
        slice_label = func.coalesce(Run.runner_name, Run.execution_target)
        label_col = slice_label.label("label")  # type: ignore[assignment]
        query = (
            db.query(
                label_col,
                func.count(Run.id).label("count"),
                func.coalesce(func.sum(Run.duration_seconds), 0).label("total_duration_seconds"),
            )
            .filter(*base_filter, Run.execution_target.isnot(None))
            .group_by(slice_label)
        )
    else:  # user
        label_col = Run.runnedBy.label("label")
        query = (
            db.query(
                label_col,
                func.count(Run.id).label("count"),
                func.coalesce(func.sum(Run.duration_seconds), 0).label("total_duration_seconds"),
            )
            .filter(*base_filter)
            .group_by(Run.runnedBy)
        )

    rows = query.all()
    data = [
        {
            "label": TARGET_DISPLAY.get(row.label, row.label)
            if group_by == "target"
            else row.label,
            "count": int(row.count),  # type: ignore[call-overload]
            "total_duration_seconds": round(float(row.total_duration_seconds or 0), 2),
        }
        for row in rows
    ]

    return {"data": data}


def run_flow(db: Session, *, from_date: str | None, to_date: str | None, top_plays: int) -> dict:
    start_date = parse_date(from_date)
    end_date = parse_date(to_date)

    base_filter = []
    if start_date:
        base_filter.append(func.date(Run.runnedAt) >= start_date)
    if end_date:
        base_filter.append(func.date(Run.runnedAt) <= end_date)

    top_rows = (
        db.query(Play.name.label("label"), func.count(Run.id).label("count"))
        .join(Play, Run.play_id == Play.id)
        .filter(*base_filter)
        .group_by(Play.name)
        .order_by(func.count(Run.id).desc())
        .limit(top_plays)
        .all()
    )
    top_play_names = {row.label for row in top_rows}

    # `top_play_names` is bound as a default so the closure captures this
    # iteration's value rather than looking it up later (ruff B023). Harmless
    # today — the session generator yields once — but it stops being harmless
    # the moment this loop gains a second pass.
    def play_node(name: str, top: set[str] = top_play_names) -> str:
        return name if name in top else "Other"

    # Named runners are their own source. Null targets map to "Unknown" so
    # both hops cover the same runs and the flow stays conserved across the
    # middle layer.
    target_col = func.coalesce(Run.runner_name, Run.execution_target, "unknown")

    hop1_rows = (
        db.query(
            target_col.label("source"),
            Play.name.label("target"),
            func.count(Run.id).label("value"),
        )
        .join(Play, Run.play_id == Play.id)
        .filter(*base_filter)
        .group_by(target_col, Play.name)
        .all()
    )
    hop2_rows = (
        db.query(
            Play.name.label("source"),
            Run.status.label("target"),
            func.count(Run.id).label("value"),
        )
        .join(Play, Run.play_id == Play.id)
        .filter(*base_filter)
        .group_by(Play.name, Run.status)
        .all()
    )

    links: dict[tuple[str, str], int] = {}
    for row in hop1_rows:
        key = (_flow_source(row.source, TARGET_DISPLAY), play_node(row.target))
        links[key] = links.get(key, 0) + int(row.value)
    for row in hop2_rows:
        key = (play_node(row.source), row.target)
        links[key] = links.get(key, 0) + int(row.value)

    return {
        "links": [
            {"source": source, "target": target, "value": value}
            for (source, target), value in links.items()
        ]
    }
