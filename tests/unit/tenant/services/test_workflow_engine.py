"""Workflow engine: which nodes start, skip or end a run, and when."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException

from tenant.models.Play import Play
from tenant.models.Run import Run
from tenant.models.Workflow import Workflow, WorkflowNodeRun
from tenant.services import workflow_engine as engine
from tenant.services.workflow_engine import next_steps, outcome
from tenant.services.workflow_graph import WorkflowGraphIn, build_graph
from tenant.utils.auth_permissions import resolve_permission_blueprints

pytestmark = pytest.mark.unit

NS = "tenant-a"


def _graph(nodes, edges):
    return {
        "nodes": [{"key": k, "kind": kind, "play_id": 1} for k, kind in nodes],
        "edges": [{"source": s, "target": t, "condition": c} for s, t, c in edges],
    }


@pytest.mark.parametrize(
    ("statuses", "start", "skip"),
    [
        ({"a": "pending", "b": "pending"}, ["a"], []),
        ({"a": "succeeded", "b": "pending"}, ["b"], []),
        ({"a": "failed", "b": "pending"}, [], ["b"]),
        ({"a": "skipped", "b": "pending"}, [], ["b"]),
        ({"a": "running", "b": "pending"}, [], []),
    ],
)
def test_a_node_starts_when_its_parent_link_matches(statuses, start, skip):
    graph = _graph([("a", "play"), ("b", "play")], [("a", "b", "success")])
    assert next_steps(graph, statuses) == (start, skip)


def test_any_matching_parent_starts_a_node_and_always_matches_both_outcomes():
    graph = _graph(
        [("a", "play"), ("b", "play"), ("c", "play")],
        [("a", "c", "success"), ("b", "c", "always")],
    )
    assert next_steps(graph, {"a": "running", "b": "denied", "c": "pending"}) == (["c"], [])


def test_a_failure_without_a_handler_fails_the_workflow():
    unhandled = _graph([("a", "play"), ("b", "play")], [("a", "b", "success")])
    handled = _graph([("a", "play"), ("b", "play")], [("a", "b", "failure")])

    assert outcome(unhandled, {"a": "failed", "b": "skipped"}) == "failed"
    assert outcome(handled, {"a": "failed", "b": "succeeded"}) == "succeeded"
    assert outcome(handled, {"a": "failed", "b": "pending"}) == "running"
    assert outcome(handled, {"a": "awaiting_approval", "b": "pending"}) == "awaiting_approval"


@pytest.fixture
def wf(tenant_db, monkeypatch):
    """A workflow: build -(success)-> approve -(success)-> deploy, build -(failure)-> rollback."""

    @contextmanager
    def scope(_namespace):
        tenant_db.expire_all()
        yield tenant_db

    monkeypatch.setattr(engine, "session_scope", scope)
    launched: list[str] = []

    def fake_launch(session, namespace, run, node):
        name = f"job-{node.node_key}-{len(launched)}"
        launched.append(node.node_key)
        session.add(Run(name=name, status="running"))
        engine._set_node(session, node.id, status="running", run_name=name)

    monkeypatch.setattr(engine, "_launch_play", fake_launch)
    monkeypatch.setattr(engine, "_announce_approval", lambda *a: None)
    published: list[str] = []
    monkeypatch.setattr(engine, "publish_run_changed", lambda _ns, _run, s: published.append(s))
    workflow = Workflow(
        name="release",
        graph={
            "nodes": [
                {"key": "build", "kind": "play", "play_id": 1},
                {"key": "approve", "kind": "approval", "approval_timeout_minutes": 60},
                {"key": "deploy", "kind": "play", "play_id": 1},
                {"key": "rollback", "kind": "play", "play_id": 1},
            ],
            "edges": [
                {"source": "build", "target": "approve", "condition": "success"},
                {"source": "approve", "target": "deploy", "condition": "success"},
                {"source": "build", "target": "rollback", "condition": "failure"},
            ],
        },
    )
    tenant_db.add(workflow)
    tenant_db.commit()
    workflow.published = published  # type: ignore[attr-defined]
    return workflow, launched


def _finish(db, run_name, status):
    db.query(Run).filter_by(name=run_name).update({"status": status})
    db.commit()


def _statuses(db, run):
    db.expire_all()
    rows = db.query(WorkflowNodeRun).filter_by(workflow_run_id=run.id)
    return {n.node_key: n.status for n in rows}


def test_success_path_waits_for_approval_then_deploys(tenant_db, wf):
    workflow, launched = wf
    run = engine.start_workflow(tenant_db, NS, workflow, "bob")
    assert launched == ["build"]

    _finish(tenant_db, "job-build-0", "succeeded")
    assert engine.advance(NS, run.id) == "awaiting_approval"
    assert _statuses(tenant_db, run) == {
        "build": "succeeded",
        "approve": "awaiting_approval",
        "deploy": "pending",
        "rollback": "skipped",
    }
    # Advancing again changes nothing and starts nothing twice.
    assert engine.advance(NS, run.id) == "awaiting_approval"
    assert launched == ["build"]

    assert engine.decide(NS, run, "approve", True, "alice")
    assert not engine.decide(NS, run, "approve", False, "alice")  # already decided
    assert launched == ["build", "deploy"]
    _finish(tenant_db, "job-deploy-1", "succeeded")
    assert engine.advance(NS, run.id) == "succeeded"


def test_a_handled_failure_runs_the_rollback_and_the_workflow_succeeds(tenant_db, wf):
    workflow, launched = wf
    run = engine.start_workflow(tenant_db, NS, workflow, "bob")

    _finish(tenant_db, "job-build-0", "failed")
    engine.advance(NS, run.id)
    assert launched == ["build", "rollback"]
    _finish(tenant_db, "job-rollback-1", "succeeded")

    assert engine.advance(NS, run.id) == "succeeded"
    assert _statuses(tenant_db, run)["deploy"] == "skipped"


def test_a_denied_approval_ends_the_workflow_denied(tenant_db, wf):
    workflow, launched = wf
    run = engine.start_workflow(tenant_db, NS, workflow, "bob")
    _finish(tenant_db, "job-build-0", "succeeded")
    engine.advance(NS, run.id)

    engine.decide(NS, run, "approve", False, "alice")

    # Not "failed": a person stopped it, no play failed.
    assert engine.advance(NS, run.id) == "denied"
    tenant_db.refresh(run)
    assert run.finished_at is not None
    assert launched == ["build"]


def test_a_failed_play_next_to_a_denial_still_fails_the_workflow():
    graph = {"edges": []}
    assert outcome(graph, {"a": "denied", "b": "failed"}) == "failed"
    assert outcome(graph, {"a": "denied", "b": "succeeded"}) == "denied"


def test_an_approval_times_out(tenant_db, wf):
    workflow, _ = wf
    run = engine.start_workflow(tenant_db, NS, workflow, "bob")
    _finish(tenant_db, "job-build-0", "succeeded")
    engine.advance(NS, run.id)
    tenant_db.query(WorkflowNodeRun).filter_by(node_key="approve").update(
        {"started_at": datetime.now(UTC) - timedelta(minutes=61)}
    )
    tenant_db.commit()

    assert engine.advance(NS, run.id) == "failed"
    assert _statuses(tenant_db, run)["approve"] == "timed_out"


def test_cancel_stops_the_run_and_its_plays(tenant_db, wf, monkeypatch):
    workflow, _ = wf
    run = engine.start_workflow(tenant_db, NS, workflow, "bob")
    cancelled = []

    class FakeRunner:
        def cancel(self, name, namespace):
            cancelled.append(name)
            return type("R", (), {"success": True, "message": ""})()

    monkeypatch.setattr("tenant.services.playbook_runner.PlaybookRunner", FakeRunner)

    assert engine.cancel(NS, run)
    assert not engine.cancel(NS, run)
    assert cancelled == ["job-build-0"]
    assert set(_statuses(tenant_db, run).values()) == {"cancelled"}
    assert engine.advance(NS, run.id) == "cancelled"


def _save(db, nodes, edges=()):
    graph = WorkflowGraphIn.model_validate({"nodes": nodes, "edges": list(edges)})
    return build_graph(db, graph, None, cipher=None)


@pytest.mark.parametrize(
    ("nodes", "edges", "detail"),
    [
        ([{"key": "a", "kind": "play", "play": "nope"}], [], "not found"),
        ([{"key": "a", "kind": "approval", "play": "deploy"}], [], "runs no play"),
        (
            [{"key": "a", "kind": "approval"}, {"key": "b", "kind": "approval"}],
            [{"source": "a", "target": "b"}, {"source": "b", "target": "a"}],
            "loop",
        ),
        ([{"key": "a", "kind": "approval"}], [{"source": "a", "target": "z"}], "unknown node"),
        ([{"key": "a", "kind": "approval"}] * 2, [], "own key"),
    ],
)
def test_bad_graphs_are_refused(tenant_db, nodes, edges, detail):
    tenant_db.add(Play(name="deploy"))
    tenant_db.flush()
    with pytest.raises(HTTPException) as e:
        _save(tenant_db, nodes, edges)
    assert e.value.status_code == 422
    assert detail in e.value.detail


def test_a_saved_graph_keeps_play_ids_and_refuses_locked_overrides(tenant_db):
    play = Play(name="deploy", locked_launch_options=["limit"])
    tenant_db.add(play)
    tenant_db.flush()

    graph = _save(tenant_db, [{"key": "a", "kind": "play", "play": "deploy"}])
    assert graph["nodes"][0]["play_id"] == play.id

    with pytest.raises(HTTPException) as e:
        _save(
            tenant_db,
            [{"key": "a", "kind": "play", "play": "deploy", "overrides": {"limit": "web"}}],
        )
    assert "limit" in e.value.detail


def test_launch_and_cancel_need_runs_and_deciding_needs_approvals():
    assert resolve_permission_blueprints("/api/v1/workflows/release/launch") == ["runs"]
    assert resolve_permission_blueprints("/api/v1/workflow-runs/r-1/cancel") == ["runs"]
    assert resolve_permission_blueprints("/api/v1/workflow-runs/r-1/approvals/gate") == [
        "approvals"
    ]
    assert resolve_permission_blueprints("/api/v1/workflow-runs/r-1") == ["workflows"]
    assert resolve_permission_blueprints("/api/v1/workflows/release") == ["workflows"]


def test_every_change_is_published_and_a_quiet_advance_is_not(tenant_db, wf):
    workflow, _ = wf
    published = workflow.published
    run = engine.start_workflow(tenant_db, NS, workflow, "bob")
    assert published == ["running"]  # build launched

    published.clear()
    assert engine.advance(NS, run.id) == "running"
    assert published == []  # nothing moved

    _finish(tenant_db, "job-build-0", "succeeded")
    engine.advance(NS, run.id)
    assert published[-1] == "awaiting_approval"

    published.clear()
    engine.decide(NS, run, "approve", False, "alice")
    assert published[0] == "awaiting_approval"  # the decision itself
    assert published[-1] == "denied"


def test_cancel_is_published(tenant_db, wf, monkeypatch):
    workflow, _ = wf
    monkeypatch.setattr(
        "tenant.services.playbook_runner.PlaybookRunner",
        lambda: type("R", (), {"cancel": lambda *a: type("X", (), {"success": True})()})(),
    )
    run = engine.start_workflow(tenant_db, NS, workflow, "bob")
    workflow.published.clear()

    assert engine.cancel(NS, run)
    assert workflow.published == ["cancelled"]


def test_a_run_change_also_invalidates_the_canvas(monkeypatch):
    calls = []
    monkeypatch.setattr(engine, "get_redis", lambda: type("R", (), {"publish": lambda *a: None})())
    monkeypatch.setattr(
        "tenant.services.topology_events.publish_topology_changed", lambda ns: calls.append(ns)
    )

    engine.publish_run_changed(NS, "release-1", "running")

    assert calls == [NS]


def test_a_busy_network_defers_the_step_and_it_starts_once_free(tenant_db, monkeypatch):
    """Regression: a retryable 503 (VPN network busy) escaped the launch, leaving the step
    "launching" with no play run until the 10-minute stale check failed it."""
    from tenant.services.monitor_admission import capacity_error
    from tenant.services.runner_types import JobResult

    @contextmanager
    def scope(_namespace):
        tenant_db.expire_all()
        yield tenant_db

    monkeypatch.setattr(engine, "session_scope", scope)
    monkeypatch.setattr(engine, "fernet_secret_key", lambda: "key")
    monkeypatch.setattr("tenant.services.billing_gate.ensure_runs_allowed", lambda ns: None)
    monkeypatch.setattr("tenant.services.run_events.record_run_event", lambda *a: None)
    monkeypatch.setattr(engine, "publish_run_changed", lambda *a: None)
    busy = {"on": True}
    launches = []

    def fake_run(self, play, fernet_key, job_name, namespace, user_id, **kwargs):
        launches.append(job_name)
        if busy["on"]:
            raise capacity_error(message="The network wireguard is busy")
        tenant_db.add(Run(name=job_name, status="running"))
        tenant_db.flush()
        return JobResult("started", 200, run_name=job_name)

    monkeypatch.setattr("tenant.services.playbook_runner.PlaybookRunner.run", fake_run)
    play = Play(name="deploy")
    tenant_db.add(play)
    tenant_db.flush()
    workflow = Workflow(
        name="ship",
        graph={"nodes": [{"key": "go", "kind": "play", "play_id": play.id}], "edges": []},
    )
    tenant_db.add(workflow)
    tenant_db.commit()

    run = engine.start_workflow(tenant_db, NS, workflow, "bob")
    node = tenant_db.query(WorkflowNodeRun).filter_by(node_key="go").one()
    assert (node.status, node.run_name) == ("deferred", "")
    assert "busy" in node.message
    assert len(launches) == 1  # no retry loop inside one advance
    assert engine.advance(NS, run.id) == "running"
    assert len(launches) == 1  # too soon to retry

    busy["on"] = False
    node.started_at = datetime.now(UTC) - engine.DEFERRED_RETRY_AFTER
    tenant_db.commit()
    engine.advance(NS, run.id)
    tenant_db.refresh(node)
    assert node.status == "running" and node.run_name == launches[-1]


def test_a_step_that_cannot_start_notifies_and_a_started_one_does_not(tenant_db, monkeypatch):
    """A step that never starts creates no run, so no run.failed: unattended,
    nobody would hear about it."""
    from tenant.services.runner_types import JobResult

    @contextmanager
    def scope(_namespace):
        tenant_db.expire_all()
        yield tenant_db

    monkeypatch.setattr(engine, "session_scope", scope)
    monkeypatch.setattr(engine, "fernet_secret_key", lambda: "key")
    monkeypatch.setattr("tenant.services.billing_gate.ensure_runs_allowed", lambda ns: None)
    monkeypatch.setattr(engine, "publish_run_changed", lambda *a: None)
    monkeypatch.setattr(
        "tenant.services.playbook_runner.PlaybookRunner.run",
        lambda self, *a, **k: JobResult("Version is required", 422, success=False),
    )
    notified = []
    monkeypatch.setattr(
        "tenant.services.run_notifications.notify_launch_failed",
        lambda *args: notified.append(args),
    )
    play = Play(name="deploy")
    tenant_db.add(play)
    tenant_db.flush()
    workflow = Workflow(
        name="ship",
        graph={
            "nodes": [{"key": "go", "kind": "play", "label": "Ship", "play_id": play.id}],
            "edges": [],
        },
    )
    tenant_db.add(workflow)
    tenant_db.commit()

    run = engine.start_workflow(tenant_db, NS, workflow, "bob")

    node = tenant_db.query(WorkflowNodeRun).filter_by(node_key="go").one()
    assert node.status == "failed"
    assert notified == [
        (
            NS,
            "workflow",
            "ship (step Ship)",
            "Version is required",
            f"/workflow-runs/get/{run.name}",
        )
    ]


def test_a_pushed_workflow_hands_the_push_to_each_step(tenant_db, monkeypatch):
    """Each step gets the push details under its own extra vars, and the pushed
    commit only when the step's project is the pushed repository."""
    from tenant.models.Project import Project
    from tenant.services.inbound_webhooks import Push
    from tenant.services.runner_types import JobResult

    @contextmanager
    def scope(_namespace):
        tenant_db.expire_all()
        yield tenant_db

    monkeypatch.setattr(engine, "session_scope", scope)
    monkeypatch.setattr(engine, "fernet_secret_key", lambda: "key")
    monkeypatch.setattr("tenant.services.billing_gate.ensure_runs_allowed", lambda ns: None)
    monkeypatch.setattr("tenant.services.run_events.record_run_event", lambda *a: None)
    monkeypatch.setattr(engine, "publish_run_changed", lambda *a: None)
    launches = {}

    def fake_run(self, play, fernet_key, job_name, namespace, user_id, launch=None, **kwargs):
        launches[play.name] = launch
        tenant_db.add(Run(name=job_name, status="running"))
        tenant_db.flush()
        return JobResult("started", 200, run_name=job_name)

    monkeypatch.setattr("tenant.services.playbook_runner.PlaybookRunner.run", fake_run)
    pushed = Project(
        name="infra", url="https://github.com/acme/infra.git", branch="main", path="a.yml"
    )
    other = Project(
        name="other", url="https://github.com/acme/other.git", branch="main", path="a.yml"
    )
    deploy, notify = Play(name="deploy", project=pushed), Play(name="notify", project=other)
    tenant_db.add_all([deploy, notify])
    tenant_db.flush()
    workflow = Workflow(
        name="ship",
        graph={
            "nodes": [
                {"key": "a", "kind": "play", "play_id": deploy.id},
                {"key": "b", "kind": "play", "play_id": notify.id},
            ],
            "edges": [],
        },
    )
    tenant_db.add(workflow)
    tenant_db.commit()
    push = Push(
        provider="github",
        ref="refs/heads/main",
        sha="f" * 40,
        repository="acme/infra",
        repo_urls=("https://github.com/acme/infra.git",),
    )

    run = engine.start_workflow(tenant_db, NS, workflow, "webhook:gh", push=push)

    assert run.trigger["sha"] == "f" * 40
    assert launches["deploy"].git_commit == "f" * 40
    assert launches["notify"].git_commit is None
    assert "tauto_webhook_repository: acme/infra" in launches["notify"].extra_vars
