from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest
from sqlalchemy import event, select

from tenant.models.Run import Run
from tenant.services import playbook_runner as pr
from tenant.services import run_log_archive as archive
from tenant.services import run_reconcile_failures, run_state, runner_cancel
from tenant.services.run_termination import TerminationReason, build_termination_notice

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("operation", ["cancel", "reconcile"])
@pytest.mark.parametrize("archived", [False, True])
def test_terminal_updates_never_load_or_truncate_authoritative_logs(
    tenant_db, mock_redis, monkeypatch, operation, archived
):
    text = "original-output\n" * 40_000
    run = Run(name="terminal", status="running", stackTrace="" if archived else text)
    tenant_db.add(run)
    tenant_db.commit()
    run_id = run.id
    if archived:
        archive.capture_source(tenant_db, run_id, "1-main", lambda: iter([text]))
        tenant_db.commit()
    tenant_db.expire_all()

    @contextmanager
    def session_scope(namespace):
        yield tenant_db

    def forbid_full_log_load(state):
        if state.is_column_load and "stackTrace" in str(state.statement):
            raise AssertionError("Terminal update loaded the full legacy log")

    for module in (runner_cancel, run_state, run_reconcile_failures):
        monkeypatch.setattr(module, "session_scope", session_scope)
    for module in (runner_cancel, run_state):
        monkeypatch.setattr(module, "get_redis", lambda: mock_redis)
    monkeypatch.setattr("shared.cache.client.get_redis", lambda: mock_redis)
    monkeypatch.setattr("tenant.services.monitor_admission.CLEANUPS.reserve", MagicMock())
    monkeypatch.setattr(pr.PlaybookRunner, "_revoke_vpn_key", MagicMock())
    monkeypatch.setattr(pr.PlaybookRunner, "_cleanup_resources", MagicMock())
    monkeypatch.setattr(pr.PlaybookRunner, "_init_kube_manager", MagicMock(return_value=None))
    monkeypatch.setattr(run_state, "persist_archived_facts", MagicMock())
    live = MagicMock()
    monkeypatch.setattr(pr.PlaybookRunner, "_write_live_state", live)
    monkeypatch.setattr(run_state, "write_live_state", live)
    event.listen(tenant_db, "do_orm_execute", forbid_full_log_load)
    try:
        if operation == "cancel":
            pr.PlaybookRunner().cancel("terminal", "tenant-a")
            notice = "Run cancelled from the dashboard."
        else:
            notice = "Job no longer exists."
            run_reconcile_failures._mark_run_failed(
                "tenant-a",
                "terminal",
                build_termination_notice(TerminationReason.JOB_VANISHED, notice),
                reason_code=TerminationReason.JOB_VANISHED,
            )
        assert tenant_db.scalar(select(Run.status).where(Run.id == run_id)) == (
            "cancelled" if operation == "cancel" else "failed"
        )
    finally:
        event.remove(tenant_db, "do_orm_execute", forbid_full_log_load)

    complete = "".join(
        archive.iter_archive(tenant_db, run_id)
        if archived
        else archive.iter_legacy(tenant_db, run_id)
    )
    assert text in complete
    assert notice in complete
    assert len(live.call_args.args[2].encode()) <= archive.LIVE_LOG_BYTES
