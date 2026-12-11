"""Dashboard overview (counts, status breakdown, daily trend) and the runs drawer."""

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, load_only, selectinload

from shared.database.serializer import serialize
from shared.models.NamespaceUser import NamespaceUser
from tenant.models.Credential import Credential
from tenant.models.Host import Host
from tenant.models.Inventory import Inventory
from tenant.models.Play import Play
from tenant.models.Project import Project
from tenant.models.Run import Run
from tenant.schemas.runs import RunSummary
from tenant.services.statistics.common import classify_status, parse_date


def overview(db: Session, *, from_date: str | None, to_date: str | None) -> dict:
    # ── Entity counts (always unfiltered): one round-trip ──────
    entity_models = {
        "projects": Project,
        "credentials": Credential,
        "hosts": Host,
        "inventories": Inventory,
        "plays": Play,
        "runs": Run,
        "users": NamespaceUser,
    }
    counts_row = db.query(
        *(
            select(func.count()).select_from(model).scalar_subquery().label(key)
            for key, model in entity_models.items()
        )
    ).one()
    counts = {key: int(value) for key, value in counts_row._mapping.items()}

    # ── Overall status breakdown (always unfiltered) ─────────────
    by_status = {
        # Legacy rows can have a NULL status; report them rather than break the dict.
        (run_status or "unknown"): int(n)
        for run_status, n in db.query(Run.status, func.count()).group_by(Run.status).all()
    }

    # ── Execution time aggregates (always unfiltered): one query ──
    # SUM/AVG skip NULL durations, so unfinished runs don't skew them.
    duration = Run.duration_seconds
    totals = db.query(
        func.coalesce(func.sum(duration), 0).label("total"),
        func.coalesce(func.sum(case((Run.execution_target == "tauto", duration))), 0).label(
            "tauto"
        ),
        func.coalesce(func.sum(case((Run.execution_target == "customer", duration))), 0).label(
            "customer"
        ),
        func.coalesce(func.avg(duration), 0).label("average"),
        func.coalesce(func.avg(Run.queue_duration_seconds), 0).label("average_queue"),
    ).one()
    total_duration, tauto_duration, customer_duration = (
        totals.total,
        totals.tauto,
        totals.customer,
    )
    avg_duration, avg_queue = totals.average, totals.average_queue

    # ── Daily chart data (filtered by date range) ────────────────
    start_date = parse_date(from_date)
    end_date = parse_date(to_date)
    run_date_label = func.to_char(Run.runnedAt, "YYYY-MM-DD")

    chart_query = db.query(
        run_date_label.label("date"),
        Run.status,
        func.count(Run.status).label("count"),
    ).filter(Run.status.isnot(None))

    if start_date:
        chart_query = chart_query.filter(func.date(Run.runnedAt) >= start_date)
    if end_date:
        chart_query = chart_query.filter(func.date(Run.runnedAt) <= end_date)

    daily_status_counts = (
        chart_query.group_by(run_date_label, Run.status).order_by(run_date_label).all()
    )

    result: dict[str, dict] = {}
    for row_date, row_status, row_count in daily_status_counts:
        if row_date not in result:
            result[row_date] = {"date": row_date, "failed": 0, "succeed": 0}

        classified = classify_status(row_status)
        if classified is None:
            continue

        result[row_date][classified] = int(row_count)

    result_list = sorted(result.values(), key=lambda x: x.get("date") or "")

    return {
        "data": {
            "counts": counts,
            "runs": {
                "byStatus": by_status,
                "dailyCompleted": result_list,
            },
            "execution_time": {
                "total_seconds": round(float(total_duration), 2),
                "tauto_seconds": round(float(tauto_duration), 2),
                "customer_seconds": round(float(customer_duration), 2),
                "average_seconds": round(float(avg_duration), 2),
                "average_queue_seconds": round(float(avg_queue), 2),
            },
        }
    }


def runs_by_outcome(
    db: Session,
    *,
    status: str,
    from_date: str | None,
    to_date: str | None,
    page: int,
    page_size: int,
) -> dict:
    empty = {"data": [], "meta": {"total_count": 0, "page": page, "page_size": page_size}}
    status_lower = (status or "").lower().strip()

    # Build the list of raw DB status values that match the requested classification
    if status_lower.startswith("succ") or status_lower == "ok":
        match_fn = lambda s: classify_status(s) == "succeed"  # noqa: E731
    elif status_lower.startswith("fail"):
        match_fn = lambda s: classify_status(s) == "failed"  # noqa: E731
    else:
        return empty

    # Get all distinct status values first to map them
    all_statuses = [row[0] for row in db.query(Run.status).distinct().all() if row[0]]
    matching_statuses = [s for s in all_statuses if match_fn(s)]

    if not matching_statuses:
        return empty

    query = db.query(Run).filter(Run.status.in_(matching_statuses))

    start_date = parse_date(from_date)
    end_date = parse_date(to_date)
    if start_date:
        query = query.filter(func.date(Run.runnedAt) >= start_date)
    if end_date:
        query = query.filter(func.date(Run.runnedAt) <= end_date)

    total_count = query.count()
    runs = (
        query.options(
            load_only(*(getattr(Run, f) for f in RunSummary.model_fields if f != "play")),
            selectinload(Run.play).load_only(Play.name).lazyload("*"),
        )
        .order_by(Run.runnedAt.desc(), Run.id.desc())
        .limit(page_size)
        .offset((page - 1) * page_size)
        .all()
    )

    return {
        "data": serialize(runs, include=RunSummary.model_fields),
        "meta": {"total_count": total_count, "page": page, "page_size": page_size},
    }
