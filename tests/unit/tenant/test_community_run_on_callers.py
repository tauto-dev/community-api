"""A play stored with run_on=customer is refused in community (422) by every launcher,
and the refusal is recorded instead of crashing the launcher."""

import hashlib
import hmac
import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tenant.models.InboundWebhook import InboundWebhook
from tenant.models.Play import Play
from tenant.models.Schedule import Schedule
from tenant.services import inbound_webhooks, schedule_sweep
from tenant.services import workflow_engine as engine
from tenant.services.runner_scheduling import external_runners_unavailable

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 2, 10, 0, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
def refused(community, monkeypatch):
    def run(self, *a, **k):
        raise external_runners_unavailable()

    monkeypatch.setattr("tenant.services.playbook_runner.PlaybookRunner.run", run)
    monkeypatch.setattr("tenant.services.billing_gate.ensure_runs_allowed", lambda ns: None)
    monkeypatch.setattr("tenant.services.run_notifications.notify_launch_failed", MagicMock())


def test_schedule_records_the_refusal(tenant_db, monkeypatch):
    @contextmanager
    def scope(_namespace):
        yield tenant_db

    monkeypatch.setattr(schedule_sweep, "background_session_scope", scope)
    schedule = Schedule(name="nightly", cron="0 3 * * *", next_run_at=NOW - timedelta(minutes=1))
    schedule.play = Play(name="deploy", run_on="customer")
    tenant_db.add(schedule)
    tenant_db.commit()

    assert schedule_sweep.fire_due_schedules("tenant-a", NOW, "key") == 1

    tenant_db.refresh(schedule)
    assert schedule.last_error == "external_runners_unavailable"


def test_webhook_delivery_answers_422(tenant_db):
    secret, hook_id, sha = "s3cret-value", "h" * 32, "a" * 40
    play = Play(name="deploy", run_on="customer")
    tenant_db.add(play)
    tenant_db.flush()
    tenant_db.add(
        InboundWebhook(
            name="gh",
            hook_id=hook_id,
            provider="github",
            secret=inbound_webhooks.seal(tenant_db, secret),
            play_id=play.id,
            branch="main",
        )
    )
    tenant_db.commit()
    body = json.dumps(
        {
            "ref": "refs/heads/main",
            "after": sha,
            "repository": {
                "full_name": "acme/infra",
                "clone_url": "https://github.com/acme/infra.git",
            },
        }
    ).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    headers = {
        "x-hub-signature-256": signature,
        "x-github-event": "push",
        "x-github-delivery": "d-1",
    }

    outcome = inbound_webhooks.handle_delivery(tenant_db, "tenant-a", hook_id, headers, body)

    assert (outcome.status_code, outcome.message) == (422, "external_runners_unavailable")


def test_workflow_step_fails_with_the_refusal(monkeypatch):
    failed = []
    monkeypatch.setattr(engine, "_fail_node", lambda s, nid, msg, run_name="": failed.append(msg))
    monkeypatch.setattr("tenant.services.survey.load_overrides", lambda *a, **k: None)
    monkeypatch.setattr(engine, "cipher_for_session", lambda s: None)
    play = SimpleNamespace(name="deploy", survey=[], run_on="customer")
    session = MagicMock()
    session.get.return_value = play
    run = SimpleNamespace(
        name="wf-1",
        workflow_name="release",
        graph={"nodes": [{"key": "build", "kind": "play", "play_id": 1}]},
        trigger=None,
    )

    engine._launch_play(session, "tenant-a", run, SimpleNamespace(id=1, node_key="build"))

    assert failed == ["external_runners_unavailable"]
