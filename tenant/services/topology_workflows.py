"""Workflows on the workspace canvas: each with its plays and its active run's progress."""

from collections import Counter

from sqlalchemy.orm import Session

from tenant.models.Play import Play
from tenant.models.Workflow import NODE_DONE, WORKFLOW_ACTIVE, Workflow, WorkflowRun
from tenant.services.workflow_service import waiting_steps


def topology_workflows(db: Session, limit: int) -> tuple[list[dict], list[tuple[int, int]], bool]:
    """(workflow nodes, (play id, workflow id) step links, truncated) in four queries.

    A workflow's status is its latest active run's (``awaiting_approval`` while
    a step waits), or ``idle``; several active runs show the latest one.
    """
    rows = db.query(Workflow).order_by(Workflow.id).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    ids = [w.id for w in rows]

    latest: dict[int, WorkflowRun] = {}
    counts: Counter[int] = Counter()
    if ids:
        active = (
            db.query(WorkflowRun)
            .filter(WorkflowRun.workflow_id.in_(ids), WorkflowRun.status.in_(WORKFLOW_ACTIVE))
            .order_by(WorkflowRun.id.desc())
            .all()
        )
        for run in active:
            assert run.workflow_id is not None
            counts[run.workflow_id] += 1
            latest.setdefault(run.workflow_id, run)

    play_ids = {
        n["play_id"]
        for w in rows
        for n in w.graph.get("nodes", [])
        if n.get("kind") == "play" and n.get("play_id")
    }
    play_names: dict[int, str] = (
        {pid: name for pid, name in db.query(Play.id, Play.name).filter(Play.id.in_(play_ids))}
        if play_ids
        else {}
    )

    nodes: list[dict] = []
    links: list[tuple[int, int]] = []
    for w in rows:
        steps = w.graph.get("nodes", [])
        step_plays = list(
            dict.fromkeys(
                n["play_id"]
                for n in steps
                if n.get("kind") == "play" and n.get("play_id") in play_names
            )
        )
        current = latest.get(w.id)
        nodes.append(
            {
                "id": w.id,
                "name": w.name,
                "steps": len(steps),
                "status": current.status if current else "idle",
                "run": current.name if current else None,
                "active_runs": counts[w.id],
                "steps_done": (
                    sum(1 for n in current.nodes if n.status in NODE_DONE) if current else 0
                ),
                "steps_total": len(current.nodes) if current else len(steps),
                "waiting": waiting_steps(current) if current else [],
                "plays": [play_names[p] for p in step_plays],
            }
        )
        links.extend((p, w.id) for p in step_plays)
    return nodes, links, truncated


WORKFLOW_PREFIX = "workflow:"


def tag_workflow_runs(db: Session, run_nodes: list[dict]) -> None:
    """Tags each play run a workflow started with that workflow's name, in one
    query: the canvas links those run cards on to the workflow's card."""
    names = {
        n["runnedBy"][len(WORKFLOW_PREFIX) :]
        for n in run_nodes
        if (n.get("runnedBy") or "").startswith(WORKFLOW_PREFIX)
    }
    if not names:
        return
    owners: dict[str, str] = {
        name: workflow
        for name, workflow in db.query(WorkflowRun.name, WorkflowRun.workflow_name).filter(
            WorkflowRun.name.in_(names)
        )
    }
    for node in run_nodes:
        by = node.get("runnedBy") or ""
        if by.startswith(WORKFLOW_PREFIX) and by[len(WORKFLOW_PREFIX) :] in owners:
            node["workflow"] = owners[by[len(WORKFLOW_PREFIX) :]]
