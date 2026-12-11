from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from tenant.models.Run import Run
from tenant.services import playbook_runner as runner
from tenant.services import run_log_parsing, run_state, runner_persistence
from tenant.services.run_log_archive import (
    LIVE_LOG_BYTES,
    capture_source,
    iter_archive,
)
from tenant.services.run_termination import TerminationReason, build_termination_notice

pytestmark = pytest.mark.unit


@pytest.fixture
def state_db(tenant_db, monkeypatch, mock_redis):
    @contextmanager
    def scope(_):
        yield tenant_db

    for module in (run_state, runner_persistence):
        monkeypatch.setattr(module, "session_scope", scope)
        monkeypatch.setattr(module, "persist_archived_facts", lambda *args: None)
    monkeypatch.setattr(run_state, "get_redis", lambda: mock_redis)
    return tenant_db


def test_terminal_live_window_never_replaces_complete_archive(state_db, mock_redis):
    text = "PLAY [web] ***\n" + "é" * 400_000 + "\nfinished\n"
    run = Run(name="job", status="running", playbook_started=True)
    state_db.add(run)
    state_db.commit()
    capture_source(state_db, run.id, "1-main", lambda: iter([text]))
    state_db.commit()
    run_state.persist_run_state("tenant", "job", "finished", "succeeded")
    # The captured output is kept byte for byte; only the outcome line follows it.
    outcome = "\n\n[Tauto · Run succeeded]\n"
    assert "".join(iter_archive(state_db, run.id)) == text + outcome
    assert len(mock_redis._store["tauto:run_logs:tenant:job"]) <= LIVE_LOG_BYTES
    assert mock_redis._store["tauto:run_log_truncated:tenant:job"] == b"1"
    run_state.persist_run_state(
        "tenant",
        "job",
        "late error",
        "failed",
        termination_reason=TerminationReason.MONITOR_ERROR,
    )
    assert "".join(iter_archive(state_db, run.id)) == text + outcome
    state_db.expire_all()
    assert state_db.scalar(select(Run.status).where(Run.id == run.id)) == "succeeded"


def test_reconciliation_preserves_full_legacy_output(state_db):
    text = "🙂" * 400_000
    run = Run(name="legacy", status="running", stackTrace=text)
    state_db.add(run)
    state_db.commit()
    notice = build_termination_notice(TerminationReason.CLUSTER_LOST)
    run_state.persist_run_state(
        "tenant",
        "legacy",
        "bounded tail\n" + notice,
        "failed",
        termination_reason=TerminationReason.CLUSTER_LOST,
        preserve_logs=True,
    )
    state_db.refresh(run)
    assert run.stackTrace == text + "\n\n" + notice


def _recording_kube(actions, **overrides):
    def record(name, result=(True, "", 200)):
        def call(*args, **kwargs):
            actions.append(name)
            return result

        return call

    kube = SimpleNamespace(
        v1=SimpleNamespace(
            list_namespaced_pod=lambda *a, **k: (
                actions.append("release") or SimpleNamespace(items=[])
            )
        ),
        delete_job=record("delete"),
        delete_secret=record("secret"),
        delete_configmap=record("config"),
    )
    for name, value in overrides.items():
        setattr(kube, name, value)
    return kube


def test_cleanup_deletes_everything_when_final_archive_fails(monkeypatch):
    """A failed log capture may cost the last output lines — never leak the
    run's Secrets (VPN config included), its Job or its VPN credential."""
    service = runner.PlaybookRunner()
    actions = []
    service._kube_manager = _recording_kube(actions)
    monkeypatch.setattr(service, "_capture_final_logs", lambda *args: False)
    monkeypatch.setattr(service, "_revoke_vpn_key", lambda *args: actions.append("revoke"))
    service._cleanup_resources("job", "tenant")
    assert actions == ["revoke", "config"] + ["secret"] * 10 + ["release", "delete"]


def test_cleanup_reports_failed_steps_and_continues(monkeypatch):
    from structlog.testing import capture_logs

    service = runner.PlaybookRunner()
    actions = []

    def delete_secret(name, namespace):
        actions.append("secret")
        return (False, "forbidden", 403) if name.endswith("-inventory") else (True, "", 200)

    service._kube_manager = _recording_kube(actions, delete_secret=delete_secret)
    monkeypatch.setattr(service, "_capture_final_logs", lambda *args: True)
    monkeypatch.setattr(service, "_revoke_vpn_key", lambda *args: None)
    with capture_logs() as logs:
        service._cleanup_resources("job", "tenant")
    assert actions[-1] == "delete"
    [event] = [e for e in logs if e["event"] == "run.cleanup_completed"]
    assert event["log_level"] == "warning"
    assert event["failed"] == ["secret -inventory: HTTP 403"]
    assert event["logs_captured"] is True


def test_cancellation_metadata_uses_first_play_outside_live_tail():
    run = SimpleNamespace(
        name="job",
        started_at=None,
        runnedAt=None,
        playbook_started=True,
        playbook_started_at=datetime(2026, 1, 1, tzinfo=UTC),
        playbook_duration_seconds=None,
    )
    result = run_log_parsing._completion_metadata(
        run, datetime(2026, 1, 1, 0, 5, tzinfo=UTC), "tail"
    )
    assert result["playbook_started"] is True
    assert result["playbook_duration_seconds"] == 300


def test_cancel_cleanup_archives_output_emitted_during_stop_before_deletion(state_db, monkeypatch):
    from tenant.models.KubernetesManager import JobObservation
    from tenant.services import run_log_capture
    from tenant.services.run_log_retention import LOG_FINALIZER

    @contextmanager
    def scope(_):
        yield state_db

    monkeypatch.setattr(run_log_capture, "session_scope", scope)
    run = Run(name="job", status="cancelled")
    state_db.add(run)
    state_db.commit()
    capture_source(state_db, run.id, "1-main", lambda: iter(["before\n"]))
    state_db.commit()
    pod = SimpleNamespace(
        metadata=SimpleNamespace(name="pod", finalizers=[], resource_version="1"),
        status=SimpleNamespace(phase="Running"),
        spec=SimpleNamespace(containers=[SimpleNamespace(name="job")]),
    )
    output = ["before\n"]
    actions = []

    def patch_pod(name, namespace, body, **kwargs):
        pod.metadata.finalizers = body[1]["value"]
        if LOG_FINALIZER not in pod.metadata.finalizers:
            assert "".join(iter_archive(state_db, run.id)) == "before\nlast line\n"
            actions.append("release")

    def stop(*args, **kwargs):
        assert LOG_FINALIZER in pod.metadata.finalizers
        output[0] += "last line\n"
        pod.status.phase = "Failed"
        actions.append("stop")

    service = runner.PlaybookRunner()
    service._kube_manager = SimpleNamespace(
        v1=SimpleNamespace(
            list_namespaced_pod=lambda *a, **k: SimpleNamespace(items=[pod]),
            read_namespaced_pod=lambda *a, **k: pod,
            patch_namespaced_pod=patch_pod,
        ),
        batchv1_api=SimpleNamespace(patch_namespaced_job=stop),
        iter_pod_log=lambda *a, **k: iter(output),
        get_job_observation=lambda *a: JobObservation(
            "failed", "last line", 200, terminal=True, pod_name="pod"
        ),
        delete_job=lambda *a: actions.append("delete"),
        delete_secret=lambda *a: None,
        delete_configmap=lambda *a: None,
    )
    monkeypatch.setattr(service, "_revoke_vpn_key", lambda *a: None)
    service._cleanup_resources("job", "tenant")
    assert actions == ["stop", "release", "delete"]
    assert "".join(iter_archive(state_db, run.id)) == "before\nlast line\n"


def test_cleanup_releases_finalizer_when_pod_never_stops(state_db, monkeypatch):
    """Capture adds the log finalizer, then the pod outlives the stop wait:
    the finalizer must still come off (it would block job and namespace
    deletion forever) and the user is told the tail may be missing."""
    from tenant.services import run_log_capture, run_log_retention
    from tenant.services.run_log_retention import LOG_FINALIZER

    @contextmanager
    def scope(_):
        yield state_db

    monkeypatch.setattr(run_log_capture, "session_scope", scope)
    monkeypatch.setattr(run_log_retention, "STOP_WAIT_SECONDS", 0)
    run = Run(name="job", status="cancelled")
    state_db.add(run)
    state_db.commit()
    pod = SimpleNamespace(
        metadata=SimpleNamespace(name="pod", finalizers=[], resource_version="1"),
        status=SimpleNamespace(phase="Running"),
    )
    actions = []

    def patch_pod(name, namespace, body, **kwargs):
        pod.metadata.finalizers = body[1]["value"]

    service = runner.PlaybookRunner()
    service._kube_manager = SimpleNamespace(
        v1=SimpleNamespace(
            list_namespaced_pod=lambda *a, **k: SimpleNamespace(items=[pod]),
            read_namespaced_pod=lambda *a, **k: pod,
            patch_namespaced_pod=patch_pod,
        ),
        batchv1_api=SimpleNamespace(patch_namespaced_job=lambda *a, **k: None),
        delete_job=lambda *a: actions.append("delete") or (True, "", 200),
        delete_secret=lambda *a: (True, "", 200),
        delete_configmap=lambda *a: (True, "", 200),
    )
    monkeypatch.setattr(service, "_revoke_vpn_key", lambda *a: actions.append("revoke"))
    service._cleanup_resources("job", "tenant")
    assert LOG_FINALIZER not in pod.metadata.finalizers
    assert actions == ["revoke", "delete"]
    assert "[Tauto · Output incomplete]" in "".join(iter_archive(state_db, run.id))


def test_finished_run_gets_one_outcome_line_and_a_run_finished_event(state_db):
    from structlog.testing import capture_logs

    run = Run(name="job", status="running", playbook_started=True)
    state_db.add(run)
    state_db.commit()
    capture_source(state_db, run.id, "1-main", lambda: iter(["PLAY RECAP ok=1\n"]))
    state_db.commit()
    with capture_logs() as logs:
        run_state.persist_run_state("tenant", "job", "", "succeeded")
    text = "".join(iter_archive(state_db, run.id))
    assert text.rstrip().endswith("[Tauto · Run succeeded]")
    [event] = [e for e in logs if e["event"] == "run.finished"]
    assert event["status"] == "succeeded" and event["run_name"] == "job"
    # A late writer (monitor racing a finished run) must not add a second outcome.
    run_state.persist_run_state("tenant", "job", "", "failed")
    assert "Run failed" not in "".join(iter_archive(state_db, run.id))
