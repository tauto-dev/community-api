"""Rerun route: replays the original launch, optionally on other hosts."""

import pytest

from tenant.models.Play import Play
from tenant.models.Project import Project
from tenant.models.Run import Run
from tenant.routes.v1 import run_actions
from tenant.services.playbook_runner import PlaybookRunner
from tenant.services.run_overrides import RunOverrides
from tenant.services.runner_types import JobResult

pytestmark = pytest.mark.unit


@pytest.fixture
def rerun_client(route_client, tenant_db, mocker):
    play = Play(name="deploy", project=Project(name="app"))
    tenant_db.add(Run(name="r-0", play=play, status="failed", launch_overrides='{"tags": "web"}'))
    tenant_db.flush()
    mocker.patch("tenant.services.billing_gate.ensure_runs_allowed")
    mocker.patch("tenant.services.rerun_resolver.resolve_rerun", return_value=None)
    run = mocker.patch.object(
        PlaybookRunner, "run", return_value=JobResult("Run started", 200, run_name="r-1")
    )
    mocker.patch.object(run_actions, "record_run_event")
    client = route_client(run_actions)
    client.app.state.fernet_secret_key = ""
    return client, run


def test_rerun_replays_the_original_overrides(rerun_client):
    client, run = rerun_client

    resp = client.post("/api/v1/runs/r-0/rerun?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    assert run.call_args.kwargs["launch"] == RunOverrides(tags="web")


def test_rerun_on_failed_hosts_replaces_only_the_limit(rerun_client):
    client, run = rerun_client

    resp = client.post(
        "/api/v1/runs/r-0/rerun?namespace=tenant-a", json={"limit": "10.0.0.1,10.0.0.2"}
    )

    assert resp.status_code == 200, resp.text
    assert run.call_args.kwargs["launch"] == RunOverrides(tags="web", limit="10.0.0.1,10.0.0.2")


def test_rerun_rejects_other_fields(rerun_client):
    client, _ = rerun_client

    resp = client.post("/api/v1/runs/r-0/rerun?namespace=tenant-a", json={"extra_vars": "a: 1"})

    assert resp.status_code == 422
