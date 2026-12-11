"""Workflow engine: moves a workflow run's nodes along its graph.

``advance`` is the only thing that changes node states, and it is idempotent:
it can run from any replica, as often as wanted. Every start of a node is
claimed with a conditional ``UPDATE ... WHERE status = 'pending'``, so two
replicas advancing the same run start each node once.

What calls it:
- a launch (``start_workflow``) and an approval decision (``decide``);
- ``on_run_finished``, from ``persist_run_state`` when a node's play run ends;
- the schedule sweep (``advance_active_workflows``), which also times out
  approvals and catches a lost hook.

Rules (as AWX's):
- A node with no incoming link starts at launch. Any other node starts as soon
  as one finished parent's link matches: ``success`` (play succeeded, or step
  approved), ``failure`` (play failed, step denied or timed out), ``always``
  (either). A node whose parents all finished without a match is skipped.
- The workflow fails if a node failed with no ``failure``/``always`` link out
  of it; otherwise it succeeds once nothing is left to run.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote

from redis import RedisError
from sqlalchemy.orm import Session

from shared.cache.client import get_redis
from shared.crypto.fernet import cipher_for_session
from shared.database.session import session_scope
from shared.env import fernet_secret_key
from shared.observability.logging import get_logger
from tenant.models.Play import Play
from tenant.models.Run import Run
from tenant.models.Workflow import (
    NODE_DONE,
    WORKFLOW_ACTIVE,
    Workflow,
    WorkflowNodeRun,
    WorkflowRun,
)
from tenant.services.topology_events import TopologyEventBroker

if TYPE_CHECKING:
    from tenant.services.inbound_webhooks import Push

logger = get_logger(__name__)

_SUCCESS = ("succeeded", "approved")
_FAILURE = ("failed", "denied", "timed_out")
_BUSY = ("launching", "deferred", "running", "awaiting_approval")
# A step whose play couldn't start yet (its VPN network or the cluster is busy:
# a retryable 503) waits as "deferred" and is tried again this long after.
DEFERRED_RETRY_AFTER = timedelta(seconds=15)
# A claimed node whose launch never reported back (process died mid-launch).
LAUNCH_STALE_AFTER = timedelta(minutes=10)
# Each pass of advance() changes at least one node, at most a few times.
_MAX_PASSES = 301

_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="tauto-workflow")

# Live run page: a signal on ``workflow_runs:{ns}:{run}`` after each committed
# change; the client refetches the run (see run_log_events for the stream).
_EVENT_PREFIX = "workflow_runs:"
workflow_run_event_broker = TopologyEventBroker(
    pattern=f"{_EVENT_PREFIX}*", prefix=_EVENT_PREFIX, name="workflow-run"
)


def publish_run_changed(namespace: str, run_name: str, status: str) -> None:
    """Tell open run pages, and the canvas, the run changed; best-effort (both poll if lost).

    Called after every committed change: the engine writes with bulk UPDATEs,
    which the topology's session hook never sees.
    """
    from tenant.services.topology_events import publish_topology_changed

    try:
        get_redis().publish(f"{_EVENT_PREFIX}{namespace}:{run_name}", status)
    except RedisError as exc:
        logger.warning("workflow.publish_failed", namespace=namespace, run=run_name, error=str(exc))
    publish_topology_changed(namespace)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _matches(parent_status: str, condition: str) -> bool:
    if condition == "success":
        return parent_status in _SUCCESS
    if condition == "failure":
        return parent_status in _FAILURE
    return parent_status in _SUCCESS + _FAILURE  # always: any real outcome


def _node(graph: dict, key: str) -> dict:
    return next((n for n in graph.get("nodes", []) if n.get("key") == key), {})


def next_steps(graph: dict, statuses: dict[str, str]) -> tuple[list[str], list[str]]:
    """(nodes to start, nodes to skip) among the pending ones."""
    incoming: dict[str, list[tuple[str, str]]] = {k: [] for k in statuses}
    for edge in graph.get("edges", []):
        incoming.setdefault(edge["target"], []).append((edge["source"], edge["condition"]))
    start, skip = [], []
    for key, status in statuses.items():
        if status != "pending":
            continue
        parents = incoming.get(key, [])
        if not parents:
            start.append(key)
            continue
        done = [(s, c) for s, c in parents if statuses.get(s) in NODE_DONE]
        if any(_matches(statuses[s], c) for s, c in done):
            start.append(key)
        elif len(done) == len(parents):
            skip.append(key)
    return start, skip


def outcome(graph: dict, statuses: dict[str, str]) -> str:
    """The workflow's status from its nodes'."""
    if any(s == "pending" or s in _BUSY for s in statuses.values()):
        return "awaiting_approval" if "awaiting_approval" in statuses.values() else "running"
    handled = {
        e["source"] for e in graph.get("edges", []) if e["condition"] in ("failure", "always")
    }
    failed = [k for k, s in statuses.items() if s in _FAILURE and k not in handled]
    if not failed:
        return "succeeded"
    # Stopped by a person, not by a play: "denied" says so (still a failure outcome).
    return "denied" if all(statuses[k] == "denied" for k in failed) else "failed"


def _claim(
    session: Session, node: WorkflowNodeRun, to: str, now: datetime, from_status: str = "pending"
) -> bool:
    claimed = (
        session.query(WorkflowNodeRun)
        .filter(WorkflowNodeRun.id == node.id, WorkflowNodeRun.status == from_status)
        .update({"status": to, "started_at": now}, synchronize_session=False)
    )
    session.commit()
    return bool(claimed)


def _set_node(session: Session, node_id: int, **values: Any) -> None:
    session.query(WorkflowNodeRun).filter(WorkflowNodeRun.id == node_id).update(
        cast(dict[Any, Any], values), synchronize_session=False
    )
    session.commit()


def _fail_node(session: Session, node_id: int, message: str, run_name: str = "") -> None:
    _set_node(
        session,
        node_id,
        status="failed",
        message=message[:1024],
        run_name=run_name,
        finished_at=datetime.now(UTC),
    )


def _launch_play(session: Session, namespace: str, run: WorkflowRun, node: WorkflowNodeRun):
    """Start the node's play; the node ends up running or failed."""
    from fastapi import HTTPException

    from tenant.services.billing_gate import ensure_runs_allowed
    from tenant.services.job_naming import generate_job_name
    from tenant.services.playbook_runner import PlaybookRunner
    from tenant.services.run_events import record_run_event
    from tenant.services.survey import load_overrides

    def fail(message: str, run_name: str = "") -> None:
        _fail_node(session, node.id, message, run_name)
        if not run_name:  # no run, so no run.failed: say it never started
            from tenant.services.run_notifications import notify_launch_failed

            notify_launch_failed(
                namespace,
                "workflow",
                f"{run.workflow_name} (step {spec.get('label') or node.node_key})",
                message,
                f"/workflow-runs/get/{quote(run.name)}",
            )

    spec = _node(run.graph, node.node_key)
    play = session.get(Play, spec["play_id"]) if spec.get("play_id") else None
    if play is None:
        fail("The play no longer exists")
        return
    try:
        ensure_runs_allowed(namespace)
        launch = (
            load_overrides(
                json.dumps(spec["overrides"]), cipher_for_session(session), survey=play.survey
            )
            if spec.get("overrides")
            else None
        )
        if run.trigger:
            from tenant.services.inbound_webhooks import Push, push_launch

            launch = push_launch(play, Push.from_dict(run.trigger), launch)
    except (HTTPException, ValueError) as e:
        fail(str(e.detail if isinstance(e, HTTPException) else e))
        return
    job_name = generate_job_name(play.name)
    try:
        result = PlaybookRunner().run(
            play,
            fernet_secret_key(),
            job_name,
            namespace,
            f"workflow:{run.name}"[:64],
            launch=launch,
        )
    except HTTPException as e:
        detail = e.detail if isinstance(e.detail, dict) else {"message": str(e.detail)}
        message = str(detail.get("message") or e.detail)
        if detail.get("retryable"):
            # Busy (its VPN network, the cluster): wait and try again, don't fail
            # the step. Left "launching" it would hang until the stale-launch check.
            _set_node(
                session, node.id, status="deferred", message=f"Waiting to start: {message}"[:1024]
            )
            logger.info(
                "workflow.launch_deferred", namespace=namespace, run=run.name, node=node.node_key
            )
            return
        fail(message)
        return
    if not result.success and result.status_code >= 400:
        fail(result.message, result.run_name or "")
        return
    record_run_event(namespace, "started")
    _set_node(session, node.id, status="running", run_name=result.run_name or job_name)


def _sync_finished_plays(session: Session, nodes: list[WorkflowNodeRun], now: datetime) -> bool:
    """Running play nodes whose run ended take its outcome; stale launches fail."""
    changed = False
    for node in nodes:
        if node.status == "launching":
            if node.started_at and now - _aware(node.started_at) > LAUNCH_STALE_AFTER:
                _fail_node(session, node.id, "The play could not be started (launch interrupted)")
                changed = True
            continue
        if node.status != "running" or not node.run_name:
            continue
        status = session.query(Run.status).filter(Run.name == node.run_name).scalar()
        if status is None or status in ("succeeded", "failed", "cancelled"):
            _set_node(
                session,
                node.id,
                status="succeeded" if status == "succeeded" else "failed",
                finished_at=now,
                message="" if status else "The play run was deleted",
            )
            changed = True
    return changed


def _time_out_approvals(session: Session, run: WorkflowRun, now: datetime) -> bool:
    changed = False
    for node in run.nodes:
        minutes = _node(run.graph, node.node_key).get("approval_timeout_minutes")
        if node.status != "awaiting_approval" or not minutes or not node.started_at:
            continue
        if now - _aware(node.started_at) >= timedelta(minutes=minutes):
            changed |= bool(
                session.query(WorkflowNodeRun)
                .filter(
                    WorkflowNodeRun.id == node.id,
                    WorkflowNodeRun.status == "awaiting_approval",
                )
                .update({"status": "timed_out", "finished_at": now}, synchronize_session=False)
            )
    session.commit()
    return changed


def _step(session: Session, namespace: str, run_id: int) -> tuple[bool, str | None]:
    """One pass: (whether a node changed, the run's status)."""
    run = session.get(WorkflowRun, run_id)
    if run is None:
        return False, None
    if run.status not in WORKFLOW_ACTIVE:
        return False, run.status
    now = datetime.now(UTC)
    if _sync_finished_plays(session, run.nodes, now) | _time_out_approvals(session, run, now):
        publish_run_changed(namespace, run.name, run.status)
        return True, run.status
    statuses = {n.node_key: n.status for n in run.nodes}
    start, skip = next_steps(run.graph, statuses)
    changed = False
    for node in run.nodes:
        # A deferred step tries again once its wait is over (at most once per wait:
        # its retry restarts the clock, so a still-busy network never spins here).
        if (
            node.status == "deferred"
            and node.started_at
            and now - _aware(node.started_at) >= DEFERRED_RETRY_AFTER
            and _claim(session, node, "launching", now, from_status="deferred")
        ):
            changed = True
            _launch_play(session, namespace, run, node)
    for node in run.nodes:
        if node.node_key in skip:
            changed |= _claim(session, node, "skipped", now)
        elif node.node_key in start:
            if _node(run.graph, node.node_key).get("kind") == "approval":
                if _claim(session, node, "awaiting_approval", now):
                    changed = True
                    _announce_approval(namespace, run, node)
            elif _claim(session, node, "launching", now):
                changed = True
                _launch_play(session, namespace, run, node)
    if changed:
        publish_run_changed(namespace, run.name, run.status)
        return True, run.status
    status = outcome(run.graph, statuses)
    if status != run.status:
        values: dict = {"status": status}
        if status in ("succeeded", "failed", "denied"):
            values["finished_at"] = now
        session.query(WorkflowRun).filter(
            WorkflowRun.id == run_id, WorkflowRun.status.in_(WORKFLOW_ACTIVE)
        ).update(values, synchronize_session=False)
        session.commit()
        publish_run_changed(namespace, run.name, status)
        logger.info("workflow.status_changed", namespace=namespace, run=run.name, status=status)
    return False, status


def advance(namespace: str, run_id: int) -> str | None:
    """Move the run along as far as it goes now; return its status."""
    for _ in range(_MAX_PASSES):
        with session_scope(namespace) as session:
            changed, status = _step(session, namespace, run_id)
        if not changed:
            return status
    logger.error("workflow.advance_did_not_settle", namespace=namespace, run_id=run_id)
    return None


def start_workflow(
    db: Session, namespace: str, workflow: Workflow, user: str, push: Push | None = None
) -> WorkflowRun:
    """Create the run (graph copied, one pending node each) and start its first nodes.

    *push*: the webhook push that started it; each play step gets its details.
    """
    from tenant.services.job_naming import generate_job_name

    run = WorkflowRun(
        name=generate_job_name(workflow.name),
        workflow_id=workflow.id,
        workflow_name=workflow.name,
        graph=json.loads(json.dumps(workflow.graph)),
        launchedBy=user,
        trigger=push.to_dict() if push else None,
    )
    run.nodes = [WorkflowNodeRun(node_key=n["key"]) for n in workflow.graph.get("nodes", [])]
    db.add(run)
    db.commit()
    logger.info("workflow.launched", namespace=namespace, workflow=workflow.name, run=run.name)
    advance(namespace, run.id)
    db.expire_all()
    return run


def decide(namespace: str, run: WorkflowRun, node_key: str, approve: bool, user: str) -> bool:
    """Approve or deny a waiting step; False if it is not waiting (any more)."""
    with session_scope(namespace) as session:
        decided = (
            session.query(WorkflowNodeRun)
            .filter(
                WorkflowNodeRun.workflow_run_id == run.id,
                WorkflowNodeRun.node_key == node_key,
                WorkflowNodeRun.status == "awaiting_approval",
            )
            .update(
                {
                    "status": "approved" if approve else "denied",
                    "decided_by": user[:64],
                    "finished_at": datetime.now(UTC),
                },
                synchronize_session=False,
            )
        )
        session.commit()
    if decided:
        logger.info(
            "workflow.approval_decided",
            namespace=namespace,
            run=run.name,
            node=node_key,
            approved=approve,
        )
        # Advancing may change nothing else (a parallel branch still runs).
        publish_run_changed(namespace, run.name, run.status)
        advance(namespace, run.id)
    return bool(decided)


def cancel(namespace: str, run: WorkflowRun) -> bool:
    """Stop the run: nothing else starts, and its running plays are cancelled."""
    from tenant.services.playbook_runner import PlaybookRunner

    with session_scope(namespace) as session:
        now = datetime.now(UTC)
        cancelled = (
            session.query(WorkflowRun)
            .filter(WorkflowRun.id == run.id, WorkflowRun.status.in_(WORKFLOW_ACTIVE))
            .update({"status": "cancelled", "finished_at": now}, synchronize_session=False)
        )
        if not cancelled:
            session.commit()
            return False
        running = [
            name
            for (name,) in session.query(WorkflowNodeRun.run_name).filter(
                WorkflowNodeRun.workflow_run_id == run.id,
                WorkflowNodeRun.status == "running",
            )
        ]
        session.query(WorkflowNodeRun).filter(
            WorkflowNodeRun.workflow_run_id == run.id,
            WorkflowNodeRun.status.notin_(NODE_DONE),
        ).update({"status": "cancelled", "finished_at": now}, synchronize_session=False)
        session.commit()
    publish_run_changed(namespace, run.name, "cancelled")
    for run_name in running:
        result = PlaybookRunner().cancel(run_name, namespace)
        if not result.success:
            logger.warning(
                "workflow.cancel_run_failed",
                namespace=namespace,
                run=run_name,
                error=result.message,
            )
    logger.info("workflow.cancelled", namespace=namespace, run=run.name)
    return True


def _announce_approval(namespace: str, run: WorkflowRun, node: WorkflowNodeRun) -> None:
    from tenant.services.run_notifications import notify_approval_pending

    label = _node(run.graph, node.node_key).get("label") or node.node_key
    notify_approval_pending(namespace, run.name, run.workflow_name, label)


def _advance_for_run(namespace: str, run_name: str) -> None:
    try:
        with session_scope(namespace) as session:
            run_id = (
                session.query(WorkflowNodeRun.workflow_run_id)
                .filter(WorkflowNodeRun.run_name == run_name)
                .scalar()
            )
        if run_id is not None:
            advance(namespace, run_id)
    except Exception:
        logger.exception("workflow.advance_failed", namespace=namespace, run=run_name)


def on_run_finished(namespace: str, run_name: str) -> None:
    """A play run ended: if a workflow started it, move that workflow along.

    Off the caller's thread (it may be a request or a monitor); never raises.
    The sweep catches anything lost here.
    """
    try:
        _executor.submit(_advance_for_run, namespace, run_name)
    except RuntimeError:  # executor shut down (process stopping)
        logger.warning("workflow.advance_skipped_shutdown", namespace=namespace, run=run_name)


def advance_active_workflows(namespace: str) -> int:
    """Sweep step: advance every active run (timeouts, lost hooks); return how many."""
    with session_scope(namespace) as session:
        ids = [
            run_id
            for (run_id,) in session.query(WorkflowRun.id).filter(
                WorkflowRun.status.in_(WORKFLOW_ACTIVE)
            )
        ]
    for run_id in ids:
        try:
            advance(namespace, run_id)
        except Exception:
            logger.exception("workflow.advance_failed", namespace=namespace, run_id=run_id)
    return len(ids)


def shutdown(wait: bool = False) -> None:
    _executor.shutdown(wait=wait, cancel_futures=not wait)
