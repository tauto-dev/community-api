"""Workflow routes: save a graph, launch it, decide an approval."""

import pytest

from tenant.models.Play import Play
from tenant.models.Workflow import WorkflowNodeRun, WorkflowRun
from tenant.routes.v1 import workflows

pytestmark = pytest.mark.unit

NS = "?namespace=tenant-a"
GRAPH = {
    "nodes": [
        {"key": "build", "kind": "play", "play": "deploy", "overrides": {"limit": "web"}},
        {"key": "gate", "kind": "approval", "label": "Ops sign-off"},
    ],
    "edges": [{"source": "build", "target": "gate", "condition": "success"}],
}


@pytest.fixture
def client(route_client, tenant_db):
    tenant_db.add(Play(name="deploy"))
    tenant_db.flush()
    client = route_client(workflows)
    client.app.include_router(workflows.runs_router)
    return client


def test_create_shows_play_names_and_update_replaces_the_graph(client):
    resp = client.post(f"/api/v1/workflows{NS}", json={"name": "release", "graph": GRAPH})
    assert resp.status_code == 201, resp.text
    nodes = resp.json()["data"]["graph"]["nodes"]
    assert nodes[0]["play"] == "deploy"
    assert nodes[0]["overrides"] == {"limit": "web"}
    assert "play_id" not in nodes[0]

    resp = client.post(
        f"/api/v1/workflows/release{NS}",
        json={"name": "release", "graph": {"nodes": [GRAPH["nodes"][1]], "edges": []}},
    )
    assert resp.status_code == 200, resp.text
    assert [n["key"] for n in resp.json()["data"]["graph"]["nodes"]] == ["gate"]
    assert client.post(f"/api/v1/workflows{NS}", json={"name": "release"}).status_code == 409


def test_a_bad_graph_is_a_422(client):
    graph = {"nodes": GRAPH["nodes"], "edges": [{"source": "gate", "target": "gate"}]}
    resp = client.post(f"/api/v1/workflows{NS}", json={"name": "loop", "graph": graph})
    assert resp.status_code == 422


def test_launch_then_approve(client, tenant_db, monkeypatch):
    client.post(f"/api/v1/workflows{NS}", json={"name": "release", "graph": GRAPH})

    def fake_start(db, namespace, workflow, user):
        run = WorkflowRun(
            name="release-1",
            workflow_id=workflow.id,
            workflow_name=workflow.name,
            graph=workflow.graph,
            launchedBy=user,
            status="awaiting_approval",
        )
        run.nodes = [
            WorkflowNodeRun(node_key="build", status="succeeded"),
            WorkflowNodeRun(node_key="gate", status="awaiting_approval"),
        ]
        db.add(run)
        db.commit()
        return run

    monkeypatch.setattr(workflows.engine, "start_workflow", fake_start)
    monkeypatch.setattr("tenant.services.billing_gate.ensure_runs_allowed", lambda ns: None)
    resp = client.post(f"/api/v1/workflows/release/launch{NS}")
    assert resp.status_code == 202, resp.text
    assert resp.json()["run_name"] == "release-1"

    shown = client.get(f"/api/v1/workflow-runs/release-1{NS}").json()["data"]
    assert shown["workflow"] == "release"
    assert {n["node_key"]: n["status"] for n in shown["nodes"]}["gate"] == "awaiting_approval"
    listed = client.get(f"/api/v1/workflow-runs{NS}&workflow=release").json()
    assert listed["meta"]["total_count"] == 1

    decided = []
    monkeypatch.setattr(
        workflows.engine,
        "decide",
        lambda ns, run, key, approve, user: decided.append((key, approve, user)) or True,
    )
    resp = client.post(
        f"/api/v1/workflow-runs/release-1/approvals/gate{NS}", json={"decision": "approve"}
    )
    assert resp.status_code == 200, resp.text
    assert decided == [("gate", True, "bob")]
    bad = client.post(
        f"/api/v1/workflow-runs/release-1/approvals/gate{NS}", json={"decision": "maybe"}
    )
    assert bad.status_code == 422


def test_an_empty_workflow_cannot_launch(client, monkeypatch):
    monkeypatch.setattr("tenant.services.billing_gate.ensure_runs_allowed", lambda ns: None)
    client.post(f"/api/v1/workflows{NS}", json={"name": "empty"})
    assert client.post(f"/api/v1/workflows/empty/launch{NS}").status_code == 422


def test_run_events_endpoint_is_an_async_generator():
    import inspect

    assert inspect.isasyncgenfunction(workflows.get_workflow_run_events)


def test_run_status_reads_the_run_or_none(client, tenant_db, monkeypatch):
    tenant_db.add(WorkflowRun(name="release-9", workflow_name="release", status="running"))
    tenant_db.flush()

    def sessions(_ns):
        yield tenant_db

    monkeypatch.setattr(workflows, "get_db_session", sessions)
    assert workflows._run_status("tenant-a", "release-9") == "running"
    assert workflows._run_status("tenant-a", "nope") is None


def test_the_list_pages_searches_and_sorts_like_other_resources(client):
    for name in ("beta", "alpha", "gamma"):
        assert client.post(f"/api/v1/workflows{NS}", json={"name": name}).status_code == 201

    body = client.get(f"/api/v1/workflows{NS}&page_size=2").json()
    assert [w["name"] for w in body["data"]] == ["alpha", "beta"]
    assert body["meta"]["total_count"] == 3
    assert [w["name"] for w in client.get(f"/api/v1/workflows{NS}&search=gam").json()["data"]] == [
        "gamma"
    ]
    desc = client.get(f"/api/v1/workflows{NS}&sort_by=name&order=desc").json()["data"]
    assert desc[0]["name"] == "gamma"


def _run(tenant_db, name, status, workflow_name="release"):
    from tenant.models.Workflow import Workflow

    workflow = tenant_db.query(Workflow).filter_by(name=workflow_name).first()
    run = WorkflowRun(
        name=name,
        workflow_id=workflow.id if workflow else None,
        workflow_name=workflow_name,
        status=status,
        graph={"nodes": [{"key": "gate", "kind": "approval", "label": "Ops"}], "edges": []},
    )
    run.nodes = [
        WorkflowNodeRun(
            node_key="gate",
            status="awaiting_approval" if status == "awaiting_approval" else "approved",
        )
    ]
    tenant_db.add(run)
    tenant_db.flush()
    return run


def test_workflow_runs_list_filters_and_shows_progress(client, tenant_db):
    client.post(f"/api/v1/workflows{NS}", json={"name": "release"})
    _run(tenant_db, "release-1", "succeeded")
    _run(tenant_db, "release-2", "awaiting_approval")

    rows = client.get(f"/api/v1/workflow-runs{NS}&status=awaiting_approval").json()["data"]
    assert [r["name"] for r in rows] == ["release-2"]
    assert rows[0]["waiting"] == [{"node_key": "gate", "label": "Ops"}]
    assert (rows[0]["steps_done"], rows[0]["steps_total"]) == (0, 1)
    assert [
        r["name"] for r in client.get(f"/api/v1/workflow-runs{NS}&search=-1").json()["data"]
    ] == ["release-1"]
    by_name = client.get(f"/api/v1/workflow-runs{NS}&sort_by=name&order=asc").json()["data"]
    assert [r["name"] for r in by_name] == ["release-1", "release-2"]
    # "active": running or waiting, whatever the exact status (the overview's board).
    _run(tenant_db, "release-3", "running")
    active = client.get(f"/api/v1/workflow-runs{NS}&status=active&sort_by=name&order=asc").json()
    assert [r["name"] for r in active["data"]] == ["release-2", "release-3"]


def test_the_workflows_list_shows_each_ones_last_run_and_what_waits(
    client, tenant_db, count_queries
):
    client.post(f"/api/v1/workflows{NS}", json={"name": "release"})
    client.post(f"/api/v1/workflows{NS}", json={"name": "quiet"})
    _run(tenant_db, "release-1", "succeeded")
    _run(tenant_db, "release-2", "awaiting_approval")

    rows = {w["name"]: w for w in client.get(f"/api/v1/workflows{NS}").json()["data"]}
    assert rows["release"]["last_run_name"] == "release-2"
    assert rows["release"]["last_run_status"] == "awaiting_approval"
    assert (rows["release"]["active_runs"], rows["release"]["awaiting_approval"]) == (1, 1)
    assert (rows["release"]["total_runs"], rows["quiet"]["total_runs"]) == (2, 0)
    assert (rows["quiet"]["last_run_name"], rows["quiet"]["active_runs"]) == (None, 0)

    def queries():
        tenant_db.expire_all()
        with count_queries() as statements:
            assert client.get(f"/api/v1/workflows{NS}").status_code == 200
        return len(statements)

    before = queries()
    client.post(f"/api/v1/workflows{NS}", json={"name": "third"})
    _run(tenant_db, "third-1", "succeeded", workflow_name="third")
    assert queries() == before  # the status columns cost the same for any page size


def test_a_finished_workflow_run_deletes_and_an_active_one_does_not(client, tenant_db):
    from tenant.models.Run import Run

    client.post(f"/api/v1/workflows{NS}", json={"name": "release"})
    _run(tenant_db, "release-1", "succeeded")
    _run(tenant_db, "release-2", "awaiting_approval")
    tenant_db.add(Run(name="job-1", status="succeeded"))
    tenant_db.flush()

    assert client.delete(f"/api/v1/workflow-runs/release-2{NS}").status_code == 409
    assert client.delete(f"/api/v1/workflow-runs/release-1{NS}").status_code == 200
    assert tenant_db.query(WorkflowRun).filter_by(name="release-1").first() is None
    assert tenant_db.query(Run).filter_by(name="job-1").first() is not None  # play runs stay

    body = client.request(
        "DELETE", f"/api/v1/workflow-runs/bulk{NS}", json={"names": ["release-2", "nope"]}
    ).json()
    assert body["deleted"] == []
    assert set(body["errors"]) == {"release-2", "nope"}


def test_a_step_whose_play_run_was_deleted_says_so(client, tenant_db):
    from tenant.models.Run import Run

    run = _run(tenant_db, "release-9", "succeeded")
    run.nodes[0].run_name = "job-gone"
    tenant_db.add(Run(name="job-kept", status="succeeded"))
    run.nodes.append(WorkflowNodeRun(node_key="ship", status="succeeded", run_name="job-kept"))
    tenant_db.flush()

    nodes = {
        n["node_key"]: n
        for n in client.get(f"/api/v1/workflow-runs/release-9{NS}").json()["data"]["nodes"]
    }
    assert (nodes["gate"]["run_name"], nodes["gate"]["run_exists"]) == ("job-gone", False)
    assert nodes["ship"]["run_exists"] is True
