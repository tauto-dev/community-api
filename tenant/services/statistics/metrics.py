"""Execution-time metrics: summary, time series and slowest runs."""

from sqlalchemy import case, func
from sqlalchemy.orm import Session, load_only

from tenant.models.Run import Run
from tenant.services.statistics.common import parse_date


def execution_metrics(
    db: Session,
    *,
    from_date: str | None,
    to_date: str | None,
    granularity: str,
    execution_target: str | None,
    runner: str | None = None,
) -> dict:
    start_date = parse_date(from_date)
    end_date = parse_date(to_date)

    # Base filter does NOT require duration_seconds — historical runs may have NULL
    base_filter = []
    if start_date:
        base_filter.append(func.date(Run.runnedAt) >= start_date)
    if end_date:
        base_filter.append(func.date(Run.runnedAt) <= end_date)
    # Runners with runs in the range, before narrowing to one: the filter's options.
    runners = [
        name
        for (name,) in db.query(Run.runner_name)
        .filter(*base_filter, Run.runner_name.isnot(None))
        .distinct()
        .order_by(Run.runner_name)
    ]
    if execution_target:
        base_filter.append(Run.execution_target == execution_target)
    if runner:
        base_filter.append(Run.runner_name == runner)

    duration_filter = [Run.duration_seconds.isnot(None)] + base_filter

    # ── Summary ──────────────────────────────────────────────────
    total_seconds = (
        db.query(func.sum(Run.duration_seconds)).filter(*duration_filter).scalar() or 0.0
    )
    tauto_seconds = (
        db.query(func.sum(Run.duration_seconds))
        .filter(*duration_filter, Run.execution_target == "tauto")
        .scalar()
        or 0.0
    )
    customer_seconds = (
        db.query(func.sum(Run.duration_seconds))
        .filter(*duration_filter, Run.execution_target == "customer")
        .scalar()
        or 0.0
    )
    average_seconds = (
        db.query(func.avg(Run.duration_seconds)).filter(*duration_filter).scalar() or 0.0
    )
    average_queue_seconds = (
        db.query(func.avg(Run.queue_duration_seconds))
        .filter(
            Run.queue_duration_seconds.isnot(None),
            *base_filter,
        )
        .scalar()
        or 0.0
    )
    run_count = db.query(func.count(Run.id)).filter(*base_filter).scalar() or 0

    # Median and p95 in the database (Postgres, like to_char below): no row
    # is loaded into Python, however many runs the range holds.
    median_seconds, p95_seconds = (
        db.query(
            func.percentile_cont(0.5).within_group(Run.duration_seconds),
            func.percentile_cont(0.95).within_group(Run.duration_seconds),
        )
        .filter(*duration_filter)
        .one()
    )
    median_seconds = median_seconds or 0.0
    p95_seconds = p95_seconds or 0.0

    summary = {
        "total_seconds": round(float(total_seconds), 2),
        "tauto_seconds": round(float(tauto_seconds), 2),
        "customer_seconds": round(float(customer_seconds), 2),
        "average_seconds": round(float(average_seconds), 2),
        "median_seconds": round(float(median_seconds), 2),
        "p95_seconds": round(float(p95_seconds), 2),
        "average_queue_seconds": round(float(average_queue_seconds), 2),
        "run_count": int(run_count),
    }

    # ── Time-series ─────────────────────────────────────────────
    granularity_formats = {
        "daily": "YYYY-MM-DD",
        "weekly": 'IYYY-"W"IW',
        "monthly": "YYYY-MM",
    }
    fmt = granularity_formats[granularity]
    period_label = func.to_char(Run.runnedAt, fmt)

    ts_rows = (
        db.query(
            period_label.label("period"),
            func.coalesce(func.sum(Run.duration_seconds), 0).label("total_seconds"),
            func.sum(
                case(
                    (Run.execution_target == "tauto", func.coalesce(Run.duration_seconds, 0)),
                    else_=0,
                )
            ).label("tauto_seconds"),
            func.sum(
                case(
                    (
                        Run.execution_target == "customer",
                        func.coalesce(Run.duration_seconds, 0),
                    ),
                    else_=0,
                )
            ).label("customer_seconds"),
            # Pure ansible-playbook wall-time (excludes setup/provisioning/queue)
            # — the same figure billing meters. Distinct line on the chart so
            # the gap between wall-clock and billed time is visible over time,
            # not just in the period summary.
            func.coalesce(func.sum(Run.playbook_duration_seconds), 0).label("playbook_seconds"),
            func.count(Run.id).label("run_count"),
            # count(column) ignores NULLs — the denominator that matches
            # total_seconds, which only sums runs that have finished.
            # run_count above also includes in-progress/undurationed runs,
            # so total_seconds / run_count understates the true average
            # whenever a bucket has any run still missing a duration.
            func.count(Run.duration_seconds).label("duration_run_count"),
        )
        .filter(*base_filter)
        .group_by(period_label)
        .order_by(period_label)
        .all()
    )

    time_series = [
        {
            "period": row.period,
            "total_seconds": round(float(row.total_seconds or 0), 2),
            "tauto_seconds": round(float(row.tauto_seconds or 0), 2),
            "customer_seconds": round(float(row.customer_seconds or 0), 2),
            "playbook_seconds": round(float(row.playbook_seconds or 0), 2),
            "run_count": int(row.run_count or 0),
            "duration_run_count": int(row.duration_run_count or 0),
        }
        for row in ts_rows
    ]

    # ── Top runs ────────────────────────────────────────────────
    top_runs_query = (
        db.query(Run)
        .options(
            load_only(
                Run.id,
                Run.name,
                Run.duration_seconds,
                Run.execution_target,
                Run.runner_name,
                Run.status,
                Run.runnedAt,
            )
        )
        .filter(*base_filter)
        .order_by(func.coalesce(Run.duration_seconds, 0).desc())
        .limit(10)
        .all()
    )

    top_runs = [
        {
            "name": r.name,
            "duration_seconds": round(float(r.duration_seconds), 2) if r.duration_seconds else None,
            "execution_target": r.execution_target,
            "runner_name": r.runner_name,
            "status": r.status,
            "runnedAt": r.runnedAt.isoformat() if r.runnedAt else None,
        }
        for r in top_runs_query
    ]

    return {
        "summary": summary,
        "time_series": time_series,
        "top_runs": top_runs,
        "runners": runners,
    }
