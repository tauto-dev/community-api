"""
Workflows: a graph of plays and approval steps, and their runs.

Permissions (tenant/utils/auth_permissions.py): ``workflows`` for the
workflows and reading their runs; ``runs: w`` to launch or cancel one, as for a
play; ``approvals: w`` to approve or deny a step.
"""

from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from sqlalchemy.orm import load_only

from shared.database.session import get_db_session
from shared.database.sorting import apply_sort
from shared.web.schemas import (
    BulkDeleteRequest,
    BulkDeleteResponse,
    DataResponse,
    MessageResponse,
    PaginatedResponse,
)
from tenant.models.Workflow import WORKFLOW_ACTIVE, WorkflowRun
from tenant.routes.v1.play_actions import run_launch_limit
from tenant.schemas.workflows import (
    ApprovalDecision,
    WorkflowIn,
    WorkflowLaunched,
    WorkflowOut,
    WorkflowRunOut,
)
from tenant.services import audit
from tenant.services import workflow_engine as engine
from tenant.services import workflow_service as workflows
from tenant.services.run_log_events import run_log_event_stream
from tenant.utils.auth_context import NamespaceAuth

router = APIRouter(prefix="/api/v1/workflows", tags=["workflows"])
runs_router = APIRouter(prefix="/api/v1/workflow-runs", tags=["workflows"])

_RUN_SORTS = ("createdAt", "name", "status", "finished_at")


@router.get("", response_model=PaginatedResponse[WorkflowOut])
def list_workflows(
    ctx: NamespaceAuth,
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    search: str | None = Query(None, max_length=128),
    sort_by: str = Query("name"),
    order: str = Query("asc", pattern="^(asc|desc)$"),
):
    """Workflows, a page at a time (as the other resource lists)."""
    from tenant.models.Workflow import Workflow

    for db in get_db_session(ctx.namespace):
        query = db.query(Workflow)
        if search:
            query = query.filter(Workflow.name.ilike(f"%{search}%"))
        total = query.count()
        query = apply_sort(
            query, Workflow, sort_by, order, allowed=WorkflowOut.model_fields, default="name"
        )
        rows = query.offset((page - 1) * page_size).limit(page_size).all()
        stats = workflows.run_stats(db, [w.id for w in rows])
        return {
            "data": [workflows.workflow_out(db, w, stats.get(w.id)) for w in rows],
            "meta": {"total_count": total, "page": page, "page_size": page_size},
        }


@router.get("/{name}", response_model=DataResponse[WorkflowOut])
def get_workflow(name: str, ctx: NamespaceAuth):
    for db in get_db_session(ctx.namespace):
        workflow = workflows.get_workflow(db, name)
        stats = workflows.run_stats(db, [workflow.id]).get(workflow.id)
        return {"data": workflows.workflow_out(db, workflow, stats)}


@router.post("", response_model=DataResponse[WorkflowOut], status_code=status.HTTP_201_CREATED)
def create_workflow(body: WorkflowIn, ctx: NamespaceAuth):
    for db in get_db_session(ctx.namespace):
        workflow = workflows.create_workflow(db, body, ctx.user.name or "")
        return {"data": workflows.workflow_out(db, workflow)}


@router.post("/{name}", response_model=DataResponse[WorkflowOut])
def update_workflow(name: str, body: WorkflowIn, ctx: NamespaceAuth):
    for db in get_db_session(ctx.namespace):
        workflow = workflows.update_workflow(db, name, body, ctx.user.name or "")
        return {"data": workflows.workflow_out(db, workflow)}


@router.delete("/{name}", response_model=MessageResponse)
def delete_workflow(name: str, ctx: NamespaceAuth):
    for db in get_db_session(ctx.namespace):
        workflows.delete_workflow(db, name)
        return {"message": "Workflow deleted"}


@router.post(
    "/{name}/launch",
    response_model=WorkflowLaunched,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(run_launch_limit)],
)
def launch_workflow(name: str, ctx: NamespaceAuth):
    """Start a run of the workflow; its first plays start now."""
    from tenant.services.billing_gate import ensure_runs_allowed

    ensure_runs_allowed(ctx.namespace)
    for db in get_db_session(ctx.namespace):
        workflow = workflows.get_workflow(db, name)
        if not workflow.graph.get("nodes"):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="The workflow is empty"
            )
        run = engine.start_workflow(db, ctx.namespace, workflow, ctx.user.name or "")
        audit.record(db, "launch", "workflows", workflow.name)
        db.commit()
        return {"message": "Workflow started", "run_name": run.name, "status": run.status}


@runs_router.get("", response_model=PaginatedResponse[WorkflowRunOut])
def list_workflow_runs(
    ctx: NamespaceAuth,
    workflow: str | None = Query(None, max_length=64),
    search: str | None = Query(None, max_length=128),
    status_filter: str | None = Query(None, alias="status", max_length=24),
    sort_by: str = Query("createdAt"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
):
    """Workflow runs, a page at a time: the Workflows page's Activity table."""
    for db in get_db_session(ctx.namespace):
        query = db.query(WorkflowRun)
        if workflow:
            query = query.filter(WorkflowRun.workflow_name == workflow)
        if search:
            query = query.filter(WorkflowRun.name.ilike(f"%{search}%"))
        if status_filter == "active":
            query = query.filter(WorkflowRun.status.in_(WORKFLOW_ACTIVE))
        elif status_filter:
            query = query.filter(WorkflowRun.status == status_filter)
        total = query.count()
        query = apply_sort(
            query, WorkflowRun, sort_by, order, allowed=_RUN_SORTS, default="createdAt"
        )
        rows = query.offset((page - 1) * page_size).limit(page_size).all()
        return {
            "data": [workflows.run_out(db, r) for r in rows],
            "meta": {"total_count": total, "page": page, "page_size": page_size},
        }


def _run_status(namespace: str, name: str) -> str | None:
    for db in get_db_session(namespace):
        run = db.query(WorkflowRun).options(load_only(WorkflowRun.status)).filter_by(name=name)
        row = run.first()
        return row.status if row else None
    return None


@runs_router.get("/{name}/events", response_class=EventSourceResponse)
async def get_workflow_run_events(name: str, ctx: NamespaceAuth) -> AsyncIterator[ServerSentEvent]:
    """Stream a signal each time the run or one of its steps changes.

    Each event's data is the run's status; the client refetches the run. The
    first event is the current status, and the stream ends after a terminal one
    (or at once, with ``missing``). Async generator: see ``/topology/events``.
    """
    async for event in run_log_event_stream(
        ctx.namespace,
        name,
        lambda: _run_status(ctx.namespace, name),
        broker=engine.workflow_run_event_broker,
    ):
        yield event


@runs_router.delete("/bulk", response_model=BulkDeleteResponse)
def bulk_delete_workflow_runs(body: BulkDeleteRequest, ctx: NamespaceAuth) -> BulkDeleteResponse:
    """Delete finished workflow runs by name; an active one is reported, not deleted."""
    deleted: list[str] = []
    errors: dict[str, str] = {}
    for db in get_db_session(ctx.namespace):
        for name in body.names:
            try:
                workflows.delete_run(db, name)
            except HTTPException as exc:
                errors[name] = str(exc.detail)
                continue
            audit.record(db, "delete", "workflows", name)
            db.commit()
            deleted.append(name)
    return BulkDeleteResponse(deleted=deleted, errors=errors)


@runs_router.delete("/{name}", response_model=MessageResponse)
def delete_workflow_run(name: str, ctx: NamespaceAuth):
    """Delete a finished workflow run; its play runs stay (they are runs)."""
    for db in get_db_session(ctx.namespace):
        workflows.delete_run(db, name)
        audit.record(db, "delete", "workflows", name)
        db.commit()
        return {"message": "Workflow run deleted"}


@runs_router.get("/{name}", response_model=DataResponse[WorkflowRunOut])
def get_workflow_run(name: str, ctx: NamespaceAuth):
    for db in get_db_session(ctx.namespace):
        return {"data": workflows.run_out(db, workflows.get_run(db, name))}


@runs_router.post("/{name}/cancel", response_model=MessageResponse)
def cancel_workflow_run(name: str, ctx: NamespaceAuth):
    for db in get_db_session(ctx.namespace):
        run = workflows.get_run(db, name)
        if not engine.cancel(ctx.namespace, run):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=f"The run already ended ({run.status})"
            )
        audit.record(db, "cancel", "workflows", run.name)
        db.commit()
        return {"message": "Workflow run cancelled"}


@runs_router.post("/{name}/approvals/{node_key}", response_model=MessageResponse)
def decide_approval(name: str, node_key: str, body: ApprovalDecision, ctx: NamespaceAuth):
    """Approve or deny a step that waits; the workflow goes on at once."""
    approve = body.decision == "approve"
    for db in get_db_session(ctx.namespace):
        run = workflows.get_run(db, name)
        if not engine.decide(ctx.namespace, run, node_key, approve, ctx.user.name or ""):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This step is not waiting for a decision",
            )
        audit.record(db, "approve" if approve else "deny", "workflows", f"{run.name}/{node_key}")
        db.commit()
        return {"message": "Step approved" if approve else "Step denied"}
