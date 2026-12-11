"""
Runs routes for tenant API.
FastAPI implementation.
"""

from typing import cast

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import defer, load_only, selectinload

from shared.database.serializer import serialize
from shared.database.sorting import apply_sort
from shared.observability.logging import get_logger
from shared.web.schemas import (
    BulkDeleteRequest,
    BulkDeleteResponse,
    DataResponse,
    MessageResponse,
    PaginatedResponse,
)
from tenant.models.Play import Play
from tenant.models.Run import Run
from tenant.models.RunHostResult import RunHostResult
from tenant.schemas.runs import DriftOut, RunHostResultOut, RunOut, RunSummary
from tenant.services.drift import drift_report
from tenant.services.run_log_archive import (
    run_tail,
)
from tenant.services.run_provenance import related_resources
from tenant.utils.auth_context import NamespaceAuth, TenantDB

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/runs", tags=["runs"])


@router.get("", response_model=PaginatedResponse[RunSummary])
def get_all_runs(
    ctx: NamespaceAuth,
    db: TenantDB,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: str | None = Query(None),
    status_filter: str | None = Query(None, alias="status"),
    runner: str | None = Query(
        None,
        max_length=64,
        description='Runner name, or "tauto" for app-infra runs (a reserved runner name)',
    ),
    sort_by: str = Query("runnedAt"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
):
    """Get all runs."""
    query = db.query(Run)

    if search:
        query = query.filter(Run.name.ilike(f"%{search}%"))

    if status_filter:
        query = query.filter(Run.status == status_filter)

    if runner == "tauto":
        query = query.filter(Run.execution_target == "tauto")
    elif runner:
        query = query.filter(Run.runner_name == runner)

    total_count = query.count()

    if total_count == 0:
        return {
            "data": [],
            "meta": {"total_count": 0, "page": page, "page_size": page_size},
        }

    query = apply_sort(
        query, Run, sort_by, order, allowed=RunSummary.model_fields, default="runnedAt"
    )

    runs: list[Run] = (
        query.options(
            load_only(
                Run.id,
                Run.name,
                Run.play_id,
                Run.status,
                Run.runnedAt,
                Run.runnedBy,
                Run.started_at,
                Run.finished_at,
                Run.duration_seconds,
                Run.queue_duration_seconds,
                Run.execution_target,
                Run.runner_name,
            ),
            # Play name for the list column; one batched query, and none of
            # Play's own eager relationships.
            selectinload(Run.play).load_only(Play.name).lazyload("*"),
        )
        .limit(page_size)
        .offset((page - 1) * page_size)
        .all()
    )

    serialized_runs = serialize(runs, include=RunSummary.model_fields)

    return {
        "data": serialized_runs,
        "meta": {
            "total_count": total_count,
            "page": page,
            "page_size": page_size,
        },
    }


@router.get("/runners", response_model=DataResponse[list[str]])
def get_run_runners(ctx: NamespaceAuth, db: TenantDB):
    """Runner names that appear in run history — the runs filter's options.

    From the runs themselves, not the runner list: it keeps renamed and
    deleted runners filterable, and needs only runs read permission.
    """
    rows = (
        db.query(Run.runner_name)
        .filter(Run.runner_name.isnot(None))
        .distinct()
        .order_by(Run.runner_name)
    )
    return {"data": [name for (name,) in rows]}


@router.get("/{name}", response_model=DataResponse[RunOut])
def get_run(
    name: str,
    ctx: NamespaceAuth,
    db: TenantDB,
):
    """Get a specific run with output and related resource snapshots."""
    run = db.query(Run).options(defer(Run.stackTrace)).filter_by(name=name).first()
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")

    # stackTrace is deferred; run_tail reads the tail from log chunks instead.
    run_data = cast(dict, serialize(run, ["stackTrace"], include=RunOut.model_fields))
    run_data["stackTrace"], run_data["logs_truncated"] = run_tail(db, run.id)
    run_data["related_resources"] = related_resources(db, run.id)
    run_data["host_results"] = [
        RunHostResultOut.model_validate(row, from_attributes=True)
        for row in db.query(RunHostResult).filter_by(run_id=run.id).order_by(RunHostResult.host)
    ]
    report = drift_report(db, run)
    run_data["drift"] = DriftOut.model_validate(report, from_attributes=True) if report else None
    run_data["play_locked_launch_options"] = list(
        (run.play.locked_launch_options or []) if run.play else []
    )

    return {"data": run_data}


@router.delete(
    "/bulk",
    response_model=BulkDeleteResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete multiple runs by name",
)
def bulk_delete_runs(
    body: BulkDeleteRequest,
    ctx: NamespaceAuth,
    db: TenantDB,
) -> BulkDeleteResponse:
    """Delete multiple runs in one request.

    Returns a list of deleted run names and a map of any errors encountered.
    """
    deleted: list[str] = []
    errors: dict[str, str] = {}

    for name in body.names:
        run = db.query(Run).filter_by(name=name).first()
        if run is None:
            errors[name] = "Not found"
            continue
        if run.status in ("running", "pending"):
            errors[name] = "Run is still active — stop it before deleting"
            continue
        try:
            db.delete(run)
            db.commit()
            deleted.append(name)
        except Exception as e:
            db.rollback()
            logger.error("runs.failed_bulk_delete_run", name=name, error=e)
            errors[name] = str(e)

    return BulkDeleteResponse(deleted=deleted, errors=errors)


@router.delete("/{name}", response_model=MessageResponse)
def delete_run(
    name: str,
    ctx: NamespaceAuth,
    db: TenantDB,
):
    """Delete a run record."""
    run = db.query(Run).filter_by(name=name).first()
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")

    if run.status in ("running", "pending"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Run is still active — stop it before deleting",
        )

    try:
        db.delete(run)
        db.commit()
    except Exception as e:
        logger.error("runs.failed_delete_run", error=e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete run",
        ) from e

    return {"message": "Run deleted"}


@router.delete("", response_model=MessageResponse)
def delete_all_runs(
    ctx: NamespaceAuth,
    db: TenantDB,
):
    """Delete all runs in the related database (active runs are kept)."""
    try:
        # One statement, one transaction: nothing is loaded first, and the
        # child tables (log chunks, host results, resource snapshots)
        # cascade in the database.
        deleted = (
            db.query(Run)
            .filter(Run.status.notin_(["running", "pending"]))
            .delete(synchronize_session=False)
        )
        db.commit()
    except SQLAlchemyError as e:
        db.rollback()
        logger.error("runs.failed_delete_runs", error=e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error encountered while trying to delete runs",
        ) from e
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="No runs found in database"
        )

    return {"message": "Runs deleted successfully"}
