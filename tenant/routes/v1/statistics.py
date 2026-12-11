"""
Statistics routes for tenant API.
FastAPI implementation.
"""

from fastapi import APIRouter, Query

from shared.database.session import get_db_session
from shared.observability.logging import get_logger
from shared.web.schemas import DataResponse, PaginatedResponse
from tenant.schemas.runs import RunSummary
from tenant.schemas.statistics import (
    DistributionItem,
    ExecutionMetricsResponse,
    RunFlowResponse,
    StatisticsOut,
)
from tenant.services import statistics as statistics_service
from tenant.utils.auth_context import NamespaceAuth

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/statistics", tags=["statistics"])


@router.get("", response_model=DataResponse[StatisticsOut])
def get_statistics(
    ctx: NamespaceAuth,
    from_date: str | None = Query(None, description="Start date inclusive (YYYY-MM-DD)."),
    to_date: str | None = Query(None, description="End date inclusive (YYYY-MM-DD)."),
):
    """Get namespace statistics with optional date-range chart filter.

    Query parameters only affect the daily run-trend chart data.
    Entity counts and overall status breakdown are always unfiltered.
    """
    for db in get_db_session(ctx.namespace):
        return statistics_service.overview(db, from_date=from_date, to_date=to_date)
    return None


@router.get("/execution-metrics", response_model=ExecutionMetricsResponse)
def get_execution_metrics(
    ctx: NamespaceAuth,
    from_date: str | None = Query(None),
    to_date: str | None = Query(None),
    granularity: str = Query("daily", pattern="^(daily|weekly|monthly)$"),
    execution_target: str | None = Query(None, pattern="^(tauto|customer)$"),
    runner: str | None = Query(None, max_length=64, description="Only runs on this runner"),
):
    """Detailed execution metrics with time-series and percentile data."""
    for db in get_db_session(ctx.namespace):
        return statistics_service.execution_metrics(
            db,
            from_date=from_date,
            to_date=to_date,
            granularity=granularity,
            execution_target=execution_target,
            runner=runner,
        )
    return None


@router.get("/run-distribution", response_model=DataResponse[list[DistributionItem]])
def get_run_distribution(
    ctx: NamespaceAuth,
    group_by: str = Query("status", pattern="^(play|status|target|user)$"),
    from_date: str | None = Query(None),
    to_date: str | None = Query(None),
    runner: str | None = Query(None, max_length=64, description="Only runs on this runner"),
):
    """Distribute runs by a chosen dimension."""
    for db in get_db_session(ctx.namespace):
        return statistics_service.run_distribution(
            db, group_by=group_by, from_date=from_date, to_date=to_date, runner=runner
        )
    return None


@router.get("/run-flow", response_model=RunFlowResponse)
def get_run_flow(
    ctx: NamespaceAuth,
    from_date: str | None = Query(None, description="Start date inclusive (YYYY-MM-DD)."),
    to_date: str | None = Query(None, description="End date inclusive (YYYY-MM-DD)."),
    top_plays: int = Query(
        8, ge=1, le=20, description="Max play nodes; the rest fold into 'Other'."
    ),
):
    """Two-hop run flow for the Sankey chart: execution target → play → status.

    Returns label-keyed links; the frontend converts labels to node indices.
    """
    for db in get_db_session(ctx.namespace):
        return statistics_service.run_flow(
            db, from_date=from_date, to_date=to_date, top_plays=top_plays
        )
    return None


@router.get("/runs", response_model=PaginatedResponse[RunSummary])
def get_statistics_runs(
    ctx: NamespaceAuth,
    status: str = Query(..., description="Run outcome to list: 'succeeded' or 'failed'."),
    from_date: str | None = Query(None, description="Start date inclusive (YYYY-MM-DD)."),
    to_date: str | None = Query(None, description="End date inclusive (YYYY-MM-DD)."),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
):
    """List recent runs matching a status classification (succeed / failed).

    Used by the dashboard drawer to show runs the user can click on.
    Only lightweight fields are returned (no stackTrace).
    """
    for db in get_db_session(ctx.namespace):
        return statistics_service.runs_by_outcome(
            db, status=status, from_date=from_date, to_date=to_date, page=page, page_size=page_size
        )
    return None
