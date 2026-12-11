"""Run notifications: payload, signature, retries, and which targets receive a run."""

import hashlib
import hmac
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from tenant.services import run_notifications

pytestmark = pytest.mark.unit


def _run(**fields):
    base = {
        "name": "deploy-20261102",
        "status": "failed",
        "play": SimpleNamespace(name="deploy"),
        "play_id": 1,
        "runnedBy": "bob",
        "started_at": datetime(2026, 11, 2, 10, 0, tzinfo=UTC),
        "finished_at": datetime(2026, 11, 2, 10, 1, tzinfo=UTC),
        "duration_seconds": 60.0,
        "termination_reason": None,
        "scm_revision": "abc123",
    }
    return SimpleNamespace(**{**base, **fields})


def _target(**fields):
    base = {"name": "ops", "type": "webhook", "emails": "", "events": "failed", "plays": []}
    return SimpleNamespace(**{**base, **fields})


def test_event_describes_the_run_without_variables_or_logs():
    event = run_notifications.build_event("tenant-a", _run())

    assert event["event"] == "run.failed"
    assert event["run"]["url"].endswith("/core/tenant-a/runs/get/deploy-20261102")
    assert set(event["run"]) == {
        "name",
        "status",
        "play",
        "requested_by",
        "started_at",
        "finished_at",
        "duration_seconds",
        "termination_reason",
        "scm_revision",
        "url",
    }


def test_webhook_body_is_signed_over_timestamp_and_body(monkeypatch):
    sent = {}

    async def fake_post(url, body, headers):
        sent.update(url=url, body=body, headers=headers)

    monkeypatch.setattr(run_notifications, "_post", fake_post)
    event = run_notifications.build_event("tenant-a", _run())

    run_notifications.deliver(_target(), ("https://hooks.example.com/x", "s3cret"), event)

    ts = sent["headers"]["X-Tauto-Timestamp"]
    expected = hmac.new(b"s3cret", f"{ts}.".encode() + sent["body"], hashlib.sha256).hexdigest()
    assert sent["headers"]["X-Tauto-Signature"] == f"sha256={expected}"
    assert json.loads(sent["body"])["run"]["name"] == "deploy-20261102"


def test_slack_gets_a_text_message_and_no_signature(monkeypatch):
    sent = {}

    async def fake_post(url, body, headers):
        sent.update(body=json.loads(body), headers=headers)

    monkeypatch.setattr(run_notifications, "_post", fake_post)
    event = run_notifications.build_event("tenant-a", _run())

    run_notifications.deliver(_target(type="slack"), ("https://hooks.slack.com/x", ""), event)

    assert "deploy" in sent["body"]["text"] and "failed" in sent["body"]["text"]
    assert "X-Tauto-Signature" not in sent["headers"]


def _mock_transport(monkeypatch, statuses):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(statuses[min(len(calls), len(statuses)) - 1])

    monkeypatch.setattr(run_notifications, "public_transport", lambda: httpx.MockTransport(handler))

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(run_notifications.asyncio, "sleep", no_sleep)
    return calls


def test_server_errors_are_retried_then_succeed(monkeypatch):
    calls = _mock_transport(monkeypatch, [503, 502, 200])

    run_notifications.asyncio.run(run_notifications._post("https://h.example.com", b"{}", {}))

    assert len(calls) == 3


def test_a_refused_request_is_not_retried(monkeypatch):
    calls = _mock_transport(monkeypatch, [404])

    with pytest.raises(httpx.HTTPStatusError):
        run_notifications.asyncio.run(run_notifications._post("https://h.example.com", b"{}", {}))
    assert len(calls) == 1


def test_targets_match_on_outcome_and_play(tenant_db):
    from tenant.models.NotificationTarget import NotificationTarget
    from tenant.models.Play import Play

    deploy, other = Play(name="deploy"), Play(name="other")
    tenant_db.add_all(
        [
            NotificationTarget(name="all-failures", events="failed"),
            NotificationTarget(name="success-only", events="succeeded"),
            NotificationTarget(name="other-play", events="failed,succeeded", plays=[other]),
            NotificationTarget(name="deploy-play", events="failed", plays=[deploy]),
            NotificationTarget(name="off", events="failed", enabled=False),
        ]
    )
    tenant_db.flush()

    names = {t.name for t in run_notifications.targets_for(tenant_db, _run(play_id=deploy.id))}

    assert names == {"all-failures", "deploy-play"}


def test_drift_targets_match_runs_with_drift_once(tenant_db):
    from tenant.models.NotificationTarget import NotificationTarget

    tenant_db.add_all(
        [
            NotificationTarget(name="drift-only", events="drift"),
            NotificationTarget(name="both", events="succeeded,drift"),
            NotificationTarget(name="failures", events="failed"),
        ]
    )
    tenant_db.flush()
    run = _run(status="succeeded")

    def names(events):
        return [t.name for t in run_notifications.targets_for(tenant_db, run, events)]

    assert names({"succeeded", "drift"}) == ["drift-only", "both"]
    assert names({"succeeded"}) == ["both"]


def test_event_summarises_drift_without_task_names():
    from tenant.services.drift import DriftReport, HostDrift

    report = DriftReport(
        baseline_run="check-1",
        hosts=[
            HostDrift("web", "new", 2, 0, ["copy secret.txt"], ["copy secret.txt"], []),
            HostDrift("db", "clean", 0, 0, [], [], []),
        ],
    )

    event = run_notifications.build_event("tenant-a", _run(status="succeeded"), report)

    assert event["drift"] == {
        "baseline_run": "check-1",
        "drifted": 1,
        "new": 1,
        "resolved": 0,
        "hosts": ["web"],
    }
    assert "secret" not in json.dumps(event)
    assert "drift on 1 host" in run_notifications._slack_body(event)["text"]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            httpx.ConnectError("failed to reach https://h.example.com/a?token=t0p"),
            "could not connect",
        ),
        (httpx.ReadTimeout("timeout for https://h.example.com/a?token=t0p"), "timed out"),
        (ValueError("https://h.example.com/a?token=t0p"), "ValueError"),
    ],
)
def test_delivery_errors_never_carry_the_url(error, expected):
    assert run_notifications.delivery_error(error) == expected


def test_each_delivery_outcome_is_stored_on_its_target(tenant_db, mocker):
    from contextlib import contextmanager

    from tenant.models.NotificationTarget import NotificationTarget
    from tenant.models.Play import Play
    from tenant.models.Run import Run

    play = Play(name="deploy")
    tenant_db.add_all(
        [
            Run(name="r-1", play=play, status="failed"),
            NotificationTarget(name="good", events="failed"),
            NotificationTarget(name="bad", events="failed"),
        ]
    )
    tenant_db.flush()

    @contextmanager
    def scope(_namespace):
        yield tenant_db

    def deliver(target, _secrets, _event):
        if target.name == "bad":
            raise httpx.ConnectError("no route to https://h.example.com/a?token=t0p")

    mocker.patch.object(run_notifications, "session_scope", scope)
    mocker.patch.object(run_notifications, "deliver", deliver)
    mocker.patch.object(run_notifications, "decrypt_secrets", return_value=("", ""))
    mocker.patch.object(run_notifications, "notify_launcher")

    run_notifications._send_all("tenant-a", "r-1")

    targets = {t.name: t for t in tenant_db.query(NotificationTarget)}
    for target in targets.values():
        tenant_db.refresh(target)
    assert (targets["good"].last_status, targets["good"].last_error) == ("sent", "")
    assert targets["bad"].last_status == "failed"
    assert "could not connect" in targets["bad"].last_error
    assert "t0p" not in targets["bad"].last_error
    assert targets["bad"].last_attempt_at is not None


def test_inventory_syncs_notify_nobody(tenant_db, mocker):
    from contextlib import contextmanager

    from tenant.models.NotificationTarget import NotificationTarget
    from tenant.models.Run import Run

    tenant_db.add_all(
        [
            Run(name="sync-1", status="failed", kind="inventory_sync"),
            NotificationTarget(name="all", events="failed"),
        ]
    )
    tenant_db.flush()

    @contextmanager
    def scope(_namespace):
        yield tenant_db

    mocker.patch.object(run_notifications, "session_scope", scope)
    deliver = mocker.patch.object(run_notifications, "deliver")
    launcher = mocker.patch.object(run_notifications, "notify_launcher")

    run_notifications._send_all("tenant-a", "sync-1")

    deliver.assert_not_called()
    launcher.assert_not_called()


def test_an_approval_goes_only_to_targets_that_want_it(tenant_db, monkeypatch):
    from contextlib import contextmanager

    from tenant.models.NotificationTarget import NotificationTarget

    tenant_db.add(NotificationTarget(name="ops", type="slack", url="", events="approval_pending"))
    tenant_db.add(NotificationTarget(name="runs-only", type="slack", url="", events="failed"))
    tenant_db.commit()

    @contextmanager
    def scope(_namespace):
        yield tenant_db

    sent = []
    monkeypatch.setattr(run_notifications, "session_scope", scope)
    monkeypatch.setattr(
        run_notifications,
        "_deliver_approval",
        lambda target, secrets, event: sent.append((target.name, event)),
    )

    run_notifications._send_approval("tenant-a", "release-1", "release", "Ops sign-off")

    assert [name for name, _ in sent] == ["ops"]
    event = sent[0][1]
    assert event["event"] == "approval.pending"
    assert event["approval"]["url"].endswith("/core/tenant-a/workflow-runs/get/release-1")


def test_a_launch_that_cannot_start_notifies_failed_targets(tenant_db, monkeypatch):
    """An unattended launch that never starts creates no run: without this,
    nobody hears about a schedule or workflow step failing every day."""
    from contextlib import contextmanager

    from tenant.models.NotificationTarget import NotificationTarget

    tenant_db.add(NotificationTarget(name="ops", type="slack", url="", events="failed"))
    tenant_db.add(NotificationTarget(name="ok-only", type="slack", url="", events="succeeded"))
    tenant_db.commit()

    @contextmanager
    def scope(_namespace):
        yield tenant_db

    sent = []
    monkeypatch.setattr(run_notifications, "session_scope", scope)
    monkeypatch.setattr(
        run_notifications,
        "_deliver_launch_failed",
        lambda target, secrets, event: sent.append((target.name, event)),
    )

    run_notifications._send_launch_failed(
        "tenant-a", "schedule", "nightly", "Version is required", "/plays/get/deploy"
    )

    assert [name for name, _ in sent] == ["ops"]
    event = sent[0][1]
    assert event["event"] == "launch.failed"
    assert event["launch"] == {
        "kind": "schedule",
        "name": "nightly",
        "message": "Version is required",
        "url": event["launch"]["url"],
    }
    assert event["launch"]["url"].endswith("/core/tenant-a/plays/get/deploy")
