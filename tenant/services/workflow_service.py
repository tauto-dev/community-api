"""Workflow CRUD and launch, used by ``tenant/routes/v1/workflows.py``."""

from fastapi import HTTPException, status
from sqlalchemy import case, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shared.crypto.fernet import cipher_for_session
from shared.observability.logging import get_logger
from tenant.models.Workflow import NODE_DONE, WORKFLOW_ACTIVE, Workflow, WorkflowRun
from tenant.schemas.workflows import WorkflowIn
from tenant.services.workflow_graph import build_graph, graph_out

logger = get_logger(__name__)


def get_workflow(db: Session, name: str) -> Workflow:
    workflow = db.query(Workflow).filter_by(name=name).first()
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")
    return workflow


def get_run(db: Session, name: str) -> WorkflowRun:
    run = db.query(WorkflowRun).filter_by(name=name).first()
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow run not found")
    return run


def run_stats(db: Session, workflow_ids: list[int]) -> dict[int, dict]:
    """Each workflow's last run and how many of its runs are active or waiting.

    Two queries for any number of workflows (both on indexed columns), so a
    list page costs the same whatever its size.
    """
    if not workflow_ids:
        return {}
    grouped = (
        db.query(
            WorkflowRun.workflow_id,
            func.max(WorkflowRun.id),
            func.sum(case((WorkflowRun.status.in_(WORKFLOW_ACTIVE), 1), else_=0)),
            func.sum(case((WorkflowRun.status == "awaiting_approval", 1), else_=0)),
            func.count(WorkflowRun.id),
        )
        .filter(WorkflowRun.workflow_id.in_(workflow_ids))
        .group_by(WorkflowRun.workflow_id)
        .all()
    )
    latest = {
        row.id: row
        for row in db.query(
            WorkflowRun.id, WorkflowRun.name, WorkflowRun.status, WorkflowRun.createdAt
        ).filter(WorkflowRun.id.in_([g[1] for g in grouped]))
    }
    stats: dict[int, dict] = {}
    for workflow_id, last_id, active, waiting, total in grouped:
        last = latest.get(last_id)
        stats[workflow_id] = {
            "last_run_name": last.name if last else None,
            "last_run_status": last.status if last else None,
            "last_run_at": last.createdAt if last else None,
            "active_runs": int(active or 0),
            "awaiting_approval": int(waiting or 0),
            "total_runs": int(total or 0),
        }
    return stats


def workflow_out(db: Session, workflow: Workflow, stats: dict | None = None) -> dict:
    return {
        **(stats or {}),
        "id": workflow.id,
        "name": workflow.name,
        "description": workflow.description,
        "graph": graph_out(db, workflow.graph),
        "createdBy": workflow.createdBy,
        "createdAt": workflow.createdAt,
        "updatedBy": workflow.updatedBy,
        "updatedAt": workflow.updatedAt,
    }


def waiting_steps(run: WorkflowRun) -> list[dict]:
    """The approval steps of *run* that wait for a decision, with their label."""
    labels = {n["key"]: n.get("label") or n["key"] for n in run.graph.get("nodes", [])}
    return [
        {"node_key": n.node_key, "label": labels.get(n.node_key, n.node_key)}
        for n in run.nodes
        if n.status == "awaiting_approval"
    ]


def _nodes_out(db: Session, run: WorkflowRun) -> list[dict]:
    """The run's steps, each saying whether the play run it started still exists (one query)."""
    from tenant.models.Run import Run

    names = [n.run_name for n in run.nodes if n.run_name]
    existing = (
        {name for (name,) in db.query(Run.name).filter(Run.name.in_(names))} if names else set()
    )
    return [
        {
            "node_key": n.node_key,
            "status": n.status,
            "run_name": n.run_name,
            "message": n.message,
            "decided_by": n.decided_by,
            "started_at": n.started_at,
            "finished_at": n.finished_at,
            "run_exists": not n.run_name or n.run_name in existing,
        }
        for n in run.nodes
    ]


def run_out(db: Session, run: WorkflowRun) -> dict:
    return {
        "steps_done": sum(1 for n in run.nodes if n.status in NODE_DONE),
        "steps_total": len(run.nodes),
        "waiting": waiting_steps(run),
        "name": run.name,
        "workflow": run.workflow_name,
        "status": run.status,
        "graph": graph_out(db, run.graph),
        "launchedBy": run.launchedBy,
        "message": run.message,
        "createdAt": run.createdAt,
        "finished_at": run.finished_at,
        "nodes": _nodes_out(db, run),
    }


def _commit(db: Session, action: str, name: str) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="A workflow with that name already exists"
        ) from exc
    except Exception as exc:
        db.rollback()
        logger.exception("workflow_service.save_failed", action=action, workflow=name)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to {action} workflow"
        ) from exc


def create_workflow(db: Session, body: WorkflowIn, user: str) -> Workflow:
    graph = build_graph(db, body.graph, None, cipher_for_session(db))
    workflow = Workflow(name=body.name, description=body.description, graph=graph, createdBy=user)
    db.add(workflow)
    _commit(db, "create", body.name)
    return workflow


def update_workflow(db: Session, name: str, body: WorkflowIn, user: str) -> Workflow:
    workflow = get_workflow(db, name)
    graph = build_graph(db, body.graph, workflow.graph, cipher_for_session(db))
    workflow.name = body.name
    workflow.description = body.description
    workflow.graph = graph
    workflow.updatedBy = user
    _commit(db, "update", name)
    return workflow


def delete_workflow(db: Session, name: str) -> None:
    """Its runs stay (workflow_id set to NULL), with the name they were launched under."""
    db.delete(get_workflow(db, name))
    _commit(db, "delete", name)


def delete_run(db: Session, name: str) -> None:
    """Delete a finished workflow run (its steps go with it; its play runs stay: they are runs)."""
    run = get_run(db, name)
    if run.status in WORKFLOW_ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="The run is still active: cancel it first"
        )
    db.delete(run)
    db.commit()
