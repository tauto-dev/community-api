"""Changing a play's survey asks for the answers of the saved launches it breaks.

Workflow steps and schedules keep their survey answers so an unattended run
needs nobody; saving the play refuses to leave one unable to start.
"""

import json

import pytest

from shared.crypto.fernet import cipher_for_session
from tenant.models.Play import Play
from tenant.models.Schedule import Schedule
from tenant.models.Workflow import Workflow
from tenant.routes.v1 import plays_mutations
from tenant.services.survey import load_overrides

pytestmark = pytest.mark.unit

NS = "?namespace=tenant-a"
VERSION = {"variable": "version", "label": "Version", "type": "text", "required": True}
TOKEN = {"variable": "token", "label": "Token", "type": "secret"}


@pytest.fixture
def setup(route_client, tenant_db, monkeypatch):
    play = Play(name="deploy")
    tenant_db.add(play)
    tenant_db.flush()
    schedule = Schedule(name="daily", cron="0 3 * * *")
    schedule.play = play
    tenant_db.add_all(
        [
            schedule,
            Workflow(
                name="nightly",
                graph={
                    "nodes": [{"key": "go", "kind": "play", "label": "Ship", "play_id": play.id}],
                    "edges": [],
                },
            ),
        ]
    )
    tenant_db.commit()
    monkeypatch.setattr(plays_mutations, "can_write_workflows", lambda _ctx: True)
    monkeypatch.setattr(plays_mutations, "can_read_workflows", lambda _ctx: True)
    return route_client(plays_mutations)


def _save(client, survey, answers=None):
    data = {"survey": json.dumps(survey)}
    if answers is not None:
        data["launch_answers"] = json.dumps(answers)
    return client.post(f"/api/v1/plays/deploy{NS}", data=data)


def _answers_of(tenant_db, kind):
    tenant_db.expire_all()
    cipher = cipher_for_session(tenant_db)
    if kind == "schedule":
        raw = tenant_db.query(Schedule).one().overrides
    else:
        raw = json.dumps(tenant_db.query(Workflow).one().graph["nodes"][0]["overrides"])
    return load_overrides(raw, cipher).survey_answers


def test_impact_lists_the_launches_a_new_required_question_breaks(setup, tenant_db):
    resp = setup.post(
        f"/api/v1/plays/deploy/survey-impact{NS}", json={"survey": json.dumps([VERSION])}
    )

    assert resp.status_code == 200, resp.text
    found = {(x["kind"], x["name"], x["step"], x["problem"]) for x in resp.json()["data"]}
    assert found == {
        ("schedule", "daily", "", "Version is required"),
        ("workflow", "nightly", "go", "Version is required"),
    }
    tenant_db.expire_all()
    assert tenant_db.query(Play).one().survey == []  # read-only


def test_a_question_with_a_default_breaks_nothing(setup):
    survey = [{**VERSION, "default": "1.0"}]
    resp = setup.post(
        f"/api/v1/plays/deploy/survey-impact{NS}", json={"survey": json.dumps(survey)}
    )
    assert resp.json()["data"] == []
    assert _save(setup, survey).status_code == 200


def test_saving_without_the_answers_is_refused_and_changes_nothing(setup, tenant_db):
    resp = _save(setup, [VERSION])

    assert resp.status_code == 422
    assert {x["name"] for x in resp.json()["detail"]["launches"]} == {"daily", "nightly"}
    tenant_db.expire_all()
    assert tenant_db.query(Play).one().survey == []


def test_saving_with_the_answers_stores_them_in_each_launch(setup, tenant_db):
    answers = [
        {"kind": "schedule", "name": "daily", "survey_answers": {"version": "1.4"}},
        {
            "kind": "workflow",
            "name": "nightly",
            "step": "go",
            "survey_answers": {"version": "2.0", "token": "s3cret"},
        },
    ]

    resp = _save(setup, [VERSION, TOKEN], answers)

    assert resp.status_code == 200, resp.text
    assert _answers_of(tenant_db, "schedule") == {"version": "1.4"}
    assert _answers_of(tenant_db, "workflow") == {"version": "2.0", "token": "s3cret"}
    assert "s3cret" not in json.dumps(tenant_db.query(Workflow).one().graph)  # sealed


def test_a_workflow_answer_needs_the_workflows_permission(setup, monkeypatch):
    monkeypatch.setattr(plays_mutations, "can_write_workflows", lambda _ctx: False)
    answers = [
        {"kind": "workflow", "name": "nightly", "step": "go", "survey_answers": {"version": "2"}}
    ]

    resp = _save(setup, [VERSION], answers)
    assert resp.status_code == 422
    assert "Workflows write permission" in resp.json()["detail"]


def test_without_workflows_read_a_broken_step_shows_no_workflow_details(setup, monkeypatch):
    monkeypatch.setattr(plays_mutations, "can_read_workflows", lambda _ctx: False)

    impact = setup.post(
        f"/api/v1/plays/deploy/survey-impact{NS}", json={"survey": json.dumps([VERSION])}
    ).json()["data"]
    refused = _save(setup, [VERSION]).json()["detail"]["launches"]

    for launches in (impact, refused):
        workflow = next(x for x in launches if x["kind"] == "workflow")
        assert (workflow["name"], workflow["step"], workflow["answers"]) == ("A workflow", "", {})
        assert workflow["problem"] == "Version is required"
