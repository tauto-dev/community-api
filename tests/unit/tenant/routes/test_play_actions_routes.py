"""Play actions route: launching a run with launch-time overrides."""

import pytest

from tenant.models.Play import Play
from tenant.models.Project import Project
from tenant.routes.v1 import play_actions
from tenant.services.playbook_runner import PlaybookRunner
from tenant.services.run_overrides import RunOverrides
from tenant.services.runner_types import JobResult

pytestmark = pytest.mark.unit


@pytest.fixture
def run_client(route_client, tenant_db, mocker):
    tenant_db.add(Play(name="deploy", project=Project(name="app")))
    tenant_db.flush()
    mocker.patch("tenant.services.billing_gate.ensure_runs_allowed")
    run = mocker.patch.object(
        PlaybookRunner, "run", return_value=JobResult("Run started", 200, run_name="r-1")
    )
    mocker.patch.object(play_actions, "record_run_event")
    client = route_client(play_actions)
    client.app.state.fernet_secret_key = ""
    return client, run


def test_run_route_passes_overrides_to_the_runner(run_client):
    client, run = run_client

    resp = client.post(
        "/api/v1/plays/deploy/run?namespace=tenant-a",
        json={"limit": "web-1", "extra_vars": "who: launch"},
    )

    assert resp.status_code == 200, resp.text
    assert run.call_args.kwargs["launch"] == RunOverrides(limit="web-1", extra_vars="who: launch")


def test_run_route_without_body_runs_the_play_as_saved(run_client):
    client, run = run_client

    assert client.post("/api/v1/plays/deploy/run?namespace=tenant-a").status_code == 200
    assert run.call_args.kwargs["launch"] is None


def test_run_route_rejects_bad_overrides(run_client):
    client, run = run_client

    resp = client.post(
        "/api/v1/plays/deploy/run?namespace=tenant-a", json={"extra_vars": "- a list"}
    )

    assert resp.status_code == 422
    run.assert_not_called()
