"""Play schedule routes: create, list, update, delete."""

from datetime import datetime

import pytest

from tenant.models.Play import Play
from tenant.models.Schedule import Schedule
from tenant.routes.v1 import play_schedules

pytestmark = pytest.mark.unit

BASE = "/api/v1/plays/deploy/schedules"
NS = "?namespace=tenant-a"


@pytest.fixture
def client(route_client, tenant_db):
    tenant_db.add(Play(name="deploy"))
    tenant_db.flush()
    return route_client(play_schedules)


def test_create_arms_the_schedule_and_lists_it(client):
    resp = client.post(
        f"{BASE}{NS}",
        json={
            "name": "nightly",
            "cron": "0 3 * * *",
            "timezone": "Europe/Paris",
            "overrides": {"limit": "web"},
        },
    )

    assert resp.status_code == 201, resp.text
    data = resp.json()["data"]
    assert data["overrides"] == {"limit": "web"}
    assert datetime.fromisoformat(data["next_run_at"]).hour in (1, 2)  # 03:00 Paris in UTC
    listed = client.get(f"{BASE}{NS}").json()["data"]
    assert [s["name"] for s in listed] == ["nightly"]


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"name": "x", "cron": "every day"}, 422),
        ({"name": "x", "cron": "0 3 * * *", "timezone": "Nowhere/Land"}, 422),
        ({"name": "x", "cron": "0 3 * * *", "overrides": {"extra_vars": "- a"}}, 422),
        ({"name": "x", "cron": "0 3 * * *", "unknown": 1}, 422),
    ],
)
def test_create_rejects_bad_schedules(client, body, code):
    assert client.post(f"{BASE}{NS}", json=body).status_code == code


def test_duplicate_name_is_a_conflict_and_unknown_play_is_404(client):
    body = {"name": "nightly", "cron": "0 3 * * *"}
    assert client.post(f"{BASE}{NS}", json=body).status_code == 201
    assert client.post(f"{BASE}{NS}", json=body).status_code == 409
    assert client.post(f"/api/v1/plays/nope/schedules{NS}", json=body).status_code == 404


def test_disabling_clears_the_next_run_and_delete_removes_it(client):
    client.post(f"{BASE}{NS}", json={"name": "nightly", "cron": "0 3 * * *"})

    resp = client.post(f"{BASE}/nightly{NS}", json={"cron": "0 3 * * *", "enabled": False})
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["next_run_at"] is None

    assert client.delete(f"{BASE}/nightly{NS}").status_code == 200
    assert client.get(f"{BASE}{NS}").json()["data"] == []


def test_a_schedule_cannot_override_a_locked_launch_option(client, tenant_db):
    tenant_db.query(Play).filter_by(name="deploy").one().locked_launch_options = ["limit"]
    tenant_db.flush()
    body = {"name": "nightly", "cron": "0 3 * * *", "timezone": "UTC"}

    locked = client.post(f"{BASE}{NS}", json={**body, "overrides": {"limit": "web"}})
    unlocked = client.post(f"{BASE}{NS}", json={**body, "overrides": {"tags": "web"}})

    assert locked.status_code == 422
    assert "limit" in locked.json()["detail"]
    assert unlocked.status_code == 201, unlocked.text


def test_a_schedule_stores_survey_answers_with_the_secret_sealed(client, tenant_db):
    play = tenant_db.query(Play).filter_by(name="deploy").one()
    play.survey = [
        {"variable": "env", "label": "Env", "type": "text", "required": True},
        {"variable": "token", "label": "Token", "type": "secret", "required": True},
    ]
    tenant_db.flush()
    body = {"name": "nightly", "cron": "0 3 * * *"}

    missing = client.post(f"{BASE}{NS}", json={**body, "overrides": {"survey_answers": {}}})
    assert missing.status_code == 422

    answers = {"env": "prod", "token": "s3cret"}
    resp = client.post(f"{BASE}{NS}", json={**body, "overrides": {"survey_answers": answers}})
    assert resp.status_code == 201, resp.text
    assert resp.json()["data"]["overrides"]["survey_answers"]["token"] == "••••••••"
    stored = tenant_db.query(Schedule).one().overrides
    assert "s3cret" not in stored

    # Saving the masked value back keeps the stored secret.
    shown = resp.json()["data"]["overrides"]
    resp = client.post(f"{BASE}/nightly{NS}", json={"cron": "0 4 * * *", "overrides": shown})
    assert resp.status_code == 200, resp.text
    from shared.crypto.fernet import cipher_for_session
    from tenant.services.survey import load_overrides

    schedule = tenant_db.query(Schedule).one()
    tenant_db.refresh(schedule)
    launch = load_overrides(schedule.overrides, cipher_for_session(tenant_db))
    assert launch.survey_answers == answers


@pytest.fixture
def workflow_client(client, tenant_db):
    from tenant.models.Workflow import Workflow

    tenant_db.add(Workflow(name="release"))
    tenant_db.flush()
    client.app.include_router(play_schedules.workflow_router)
    return client


WF_BASE = "/api/v1/workflows/release/schedules"


def test_a_workflow_schedule_is_created_listed_and_kept_apart(workflow_client):
    body = {"name": "nightly", "cron": "0 3 * * *"}
    resp = workflow_client.post(f"{WF_BASE}{NS}", json=body)
    assert resp.status_code == 201, resp.text
    assert resp.json()["data"]["next_run_at"]

    # The same name on the play is another schedule.
    assert workflow_client.post(f"{BASE}{NS}", json=body).status_code == 201
    assert workflow_client.post(f"{WF_BASE}{NS}", json=body).status_code == 409
    assert [s["name"] for s in workflow_client.get(f"{WF_BASE}{NS}").json()["data"]] == ["nightly"]
    assert workflow_client.delete(f"{WF_BASE}/nightly{NS}").status_code == 200
    assert workflow_client.get(f"{WF_BASE}{NS}").json()["data"] == []
    assert len(workflow_client.get(f"{BASE}{NS}").json()["data"]) == 1


def test_a_workflow_schedule_takes_no_launch_options_and_needs_the_workflow(workflow_client):
    body = {"name": "x", "cron": "0 3 * * *", "overrides": {"limit": "web"}}
    resp = workflow_client.post(f"{WF_BASE}{NS}", json=body)
    assert resp.status_code == 422
    assert "launch options" in resp.text
    missing = workflow_client.get(f"/api/v1/workflows/nope/schedules{NS}")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Workflow not found"
