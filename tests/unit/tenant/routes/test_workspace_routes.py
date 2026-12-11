"""Topology, Kubernetes and blueprint routes return the documented shapes."""

import pytest

from tenant.models.Host import Host
from tenant.models.Inventory import Inventory
from tenant.models.Play import Play
from tenant.models.Run import Run
from tenant.routes.v1 import blueprints, topology

pytestmark = pytest.mark.unit


def test_topology_nodes_and_edges(route_client, tenant_db):
    host = Host(name="web")
    inv = Inventory(name="prod", hosts=[host])
    survey = [{"variable": "env", "label": "Env", "type": "text", "required": True}]
    play = Play(name="deploy", inventory=inv, survey=survey, locked_launch_options=["limit"])
    tenant_db.add_all([host, inv, play, Run(name="run-1", play=play, status="running")])
    tenant_db.flush()

    resp = route_client(topology).get("/api/v1/topology?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert [p["inventory"] for p in data["nodes"]["plays"]] == ["prod"]
    # The canvas Run needs these to ask the survey instead of failing with a 422.
    assert data["nodes"]["plays"][0]["survey"] == survey
    assert data["nodes"]["plays"][0]["locked_launch_options"] == ["limit"]
    assert [r["play"] for r in data["nodes"]["runs"]] == ["deploy"]
    assert {e["relation"] for e in data["edges"]} == {"member_of", "used_by_play", "executed_as"}


def test_topology_is_bounded_and_drops_edges_to_cut_nodes(route_client, tenant_db):
    hosts = [Host(name=f"h{i}") for i in range(3)]
    tenant_db.add_all([*hosts, Inventory(name="prod", hosts=hosts)])
    tenant_db.flush()

    data = route_client(topology).get("/api/v1/topology?namespace=tenant-a&limit=2").json()["data"]

    assert data["truncated"] is True
    assert len(data["nodes"]["hosts"]) == 2
    shown = {h["id"] for h in data["nodes"]["hosts"]}
    assert {e["source_id"] for e in data["edges"]} <= shown


def test_lists_are_paginated(route_client):
    from tenant.routes.v1 import notifications

    body = (
        route_client(notifications)
        .get("/api/v1/notifications?namespace=tenant-a&page_size=5")
        .json()
    )
    assert body["meta"] == {"total_count": 0, "page": 1, "page_size": 5}


def test_blueprints(route_client):
    resp = route_client(blueprints).get("/api/v1/blueprints?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    assert "projects" in resp.json()["data"]


def _workflow_with_waiting_run(tenant_db):
    from tenant.models.Workflow import Workflow, WorkflowNodeRun, WorkflowRun

    play = Play(name="deploy")
    tenant_db.add(play)
    tenant_db.flush()
    graph = {
        "nodes": [
            {"key": "gate", "kind": "approval", "label": "Ops sign-off"},
            {"key": "ship", "kind": "play", "play_id": play.id},
        ],
        "edges": [{"source": "gate", "target": "ship", "condition": "success"}],
    }
    workflow = Workflow(name="release", graph=graph)
    tenant_db.add(workflow)
    tenant_db.flush()
    run = WorkflowRun(
        name="release-1",
        workflow_id=workflow.id,
        workflow_name="release",
        status="awaiting_approval",
        graph=graph,
    )
    run.nodes = [
        WorkflowNodeRun(node_key="gate", status="awaiting_approval"),
        WorkflowNodeRun(node_key="ship"),
    ]
    tenant_db.add(run)
    tenant_db.flush()
    return play, workflow


def test_topology_shows_workflows_with_their_waiting_step_to_those_who_may_read_them(
    route_client, tenant_db, monkeypatch
):
    play, workflow = _workflow_with_waiting_run(tenant_db)
    client = route_client(topology)

    monkeypatch.setattr(topology, "can_read_workflows", lambda ctx: True)
    data = client.get("/api/v1/topology?namespace=tenant-a").json()["data"]
    [node] = data["nodes"]["workflows"]
    assert (node["name"], node["status"], node["run"]) == (
        "release",
        "awaiting_approval",
        "release-1",
    )
    assert (node["steps_done"], node["steps_total"], node["plays"]) == (0, 2, ["deploy"])
    assert node["waiting"] == [{"node_key": "gate", "label": "Ops sign-off"}]
    assert {
        "source_type": "play",
        "source_id": play.id,
        "target_type": "workflow",
        "target_id": workflow.id,
        "relation": "step_of",
    } in data["edges"]

    monkeypatch.setattr(topology, "can_read_workflows", lambda ctx: False)
    data = client.get("/api/v1/topology?namespace=tenant-a").json()["data"]
    assert data["nodes"]["workflows"] == []
    assert all(e["relation"] != "step_of" for e in data["edges"])


def test_topology_tags_the_play_runs_a_workflow_started(route_client, tenant_db, monkeypatch):
    from tenant.models.Workflow import WorkflowRun

    play, workflow = _workflow_with_waiting_run(tenant_db)
    run = tenant_db.query(WorkflowRun).filter_by(name="release-1").one()
    run.status = "running"
    run.nodes[0].status = "approved"
    run.nodes[1].status = "running"
    run.nodes[1].run_name = "job-deploy-1"
    started = Run(name="job-deploy-1", play=play, status="running", runnedBy="workflow:release-1")
    alone = Run(name="job-deploy-2", play=play, status="running", runnedBy="alice")
    tenant_db.add_all([started, alone])
    tenant_db.flush()
    client = route_client(topology)

    monkeypatch.setattr(topology, "can_read_workflows", lambda ctx: True)
    data = client.get("/api/v1/topology?namespace=tenant-a").json()["data"]
    by_name = {r["name"]: r for r in data["nodes"]["runs"]}
    assert by_name["job-deploy-1"]["workflow"] == "release"
    assert by_name["job-deploy-2"]["workflow"] is None

    monkeypatch.setattr(topology, "can_read_workflows", lambda ctx: False)
    data = client.get("/api/v1/topology?namespace=tenant-a").json()["data"]
    assert all(r["workflow"] is None for r in data["nodes"]["runs"])
