"""The Run row: creation, resource provenance snapshots and final log capture."""

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from fastapi import HTTPException
from fastapi import status as http_status
from sqlalchemy.exc import IntegrityError

from shared.database.session import session_scope
from shared.observability.logging import get_logger
from tenant.services.run_log_archive import run_tail
from tenant.services.run_log_capture import capture_observation, persist_archived_facts
from tenant.services.run_log_parsing import _completion_metadata
from tenant.services.run_state import TERMINAL_STATUSES
from tenant.services.run_termination import TerminationReason
from tenant.services.runner_snapshots import SnapshotMixin
from tenant.services.runner_types import JobResult, RunTarget

if TYPE_CHECKING:
    from tenant.services.rerun_resolver import RerunResolution

logger = get_logger(__name__)


class PersistenceMixin(SnapshotMixin):
    def _persist_run(
        self,
        job_name: str,
        namespace: str,
        user_id: str,
        play,
        status: str = "running",
        message: str | None = None,
        target: RunTarget | None = None,
        vpn_cleanup_token: str | None = None,
        playbook_started: bool | None = None,
        exec_overrides: "RerunResolution | None" = None,
        termination_reason: TerminationReason | None = None,
    ):
        """Create a Run record in the tenant database, capture resource
        provenance snapshots, and seed the Redis log buffer.

        ``exec_overrides`` marks this as a rerun, which changes only how
        provenance is recorded — see ``_capture_rerun_snapshots``. The Run row
        itself is built from the live ``play`` either way, so a rerun stays
        attached to the play it came from.

        ``playbook_started`` only matters when ``status`` is already terminal
        (a failure caught before any monitor could observe the run): pass
        ``False`` when the caller is certain no Job was ever submitted, and
        leave it ``None`` (unknown, stays billable — see ``pricing.
        playbook_ran``) when a Job may have been created before the failure.

        Raises HTTPException(409) when a run already owns this name. Job names
        are second-granularity (see job_naming), so a double-click or a
        frontend retry inside the same second collides on Run.name's unique
        constraint — that must surface as a conflict, not a 500.
        """
        from tenant.models.Run import Run

        with session_scope(namespace) as session:
            # None for an inventory sync, which belongs to no play.
            merged_play = session.merge(play) if play is not None else None
            normalized_status = self._normalize_run_status(status)
            run = Run(name=job_name, play=merged_play, status=normalized_status, runnedBy=user_id)
            # Set by a subclass for runs that are not plays (kind, inventory_source_id).
            for field, value in getattr(self, "_run_fields", {}).items():
                setattr(run, field, value)
            if message:
                run.stackTrace = message
            if target is not None:
                run.execution_target = target.execution_target
                run.runner_id = target.runner_id
                run.runner_name = target.runner_name
            run.vpn_cleanup_token = vpn_cleanup_token
            run.check_mode = getattr(self, "_check_mode", False)
            launch = getattr(self, "_launch", None)
            if launch is not None:
                from shared.crypto.fernet import cipher_for_session
                from tenant.services.survey import stored_overrides

                run.launch_overrides = stored_overrides(
                    launch, getattr(merged_play, "survey", None), cipher_for_session(session)
                )
            if normalized_status == "running":
                run.started_at = datetime.now(UTC)
            elif normalized_status in TERMINAL_STATUSES:
                # Created already-terminal (Kubernetes connect / preflight /
                # job-creation failure) — no monitor will ever run for this
                # row, so persist_run_state's completion path — the only other
                # place finished_at gets set — never fires. Without it here,
                # finished_at stays NULL forever, which hides the run from
                # billing's finished_after() reconciliation query entirely
                # (neither billed nor counted as excluded) even though it's
                # fully visible on Workspace/Runs pages.
                run.finished_at = datetime.now(UTC)
                run.playbook_started = playbook_started
                if termination_reason is not None:
                    run.termination_reason = str(termination_reason)
            session.add(run)
            try:
                session.flush()  # get run.id for snapshot FKs
            except IntegrityError:
                session.rollback()
                logger.warning(
                    "run.duplicate_name",
                    job_name=job_name,
                    namespace=namespace,
                )
                raise HTTPException(
                    status_code=http_status.HTTP_409_CONFLICT,
                    detail=(
                        f"A run named '{job_name}' already exists. "
                        "Wait a second and trigger the play again."
                    ),
                ) from None

            # --- Resource provenance snapshots ---
            try:
                if exec_overrides is not None:
                    self._capture_rerun_snapshots(session, run, exec_overrides)
                elif merged_play is not None:
                    self._capture_run_snapshots(session, run, merged_play)
            except Exception as snap_err:  # noqa: BLE001
                logger.warning(
                    "run.snapshot_failed",
                    job_name=job_name,
                    snap_err=snap_err,
                )

            session.commit()

        if normalized_status in TERMINAL_STATUSES:
            # Failed before it started (preflight, cluster, job creation): no
            # monitor will ever finalize it, so announce it here.
            from tenant.services.run_notifications import notify_run_finished

            notify_run_finished(namespace, job_name)

        # Seed Redis so the logs endpoint immediately returns a meaningful state
        try:
            self._write_live_state(namespace, job_name, message or "", normalized_status, "db")
        except Exception as redis_err:  # noqa: BLE001
            logger.warning("run.live_state_write_failed", job_name=job_name, redis_err=redis_err)

    def _capture_final_logs(self, job_name: str, namespace: str) -> bool:
        """Archive the run's last output before its pods are deleted.

        False means the tail may be missing; the run then carries a visible
        "Output incomplete" notice. Cleanup releases the log finalizer and
        deletes resources either way (see ``_cleanup_resources``).
        """
        from sqlalchemy import select

        from tenant.models.Run import Run
        from tenant.services.run_log_retention import stop_for_log_capture

        try:
            kube_manager = self._kube_manager
            if kube_manager is None:
                return True
            with session_scope(namespace) as session:
                run_id = session.scalar(select(Run.id).where(Run.name == job_name))
            if run_id is None:
                return True
            pod_names = stop_for_log_capture(kube_manager, job_name, namespace)
            for pod_name in pod_names or [None]:
                observation = kube_manager.get_job_observation(job_name, namespace, pod_name)
                capture_observation(namespace, job_name, kube_manager, observation)
            with session_scope(namespace) as session:
                run = session.query(Run).filter_by(name=job_name).first()
                if run is None:
                    return True
                logs, truncated = run_tail(session, run.id)
                status = run.status
                if self._is_terminal_status(status) and run.finished_at:
                    session.query(Run).filter_by(id=run.id).update(
                        _completion_metadata(run, run.finished_at, logs),
                        synchronize_session=False,
                    )
                    session.commit()
            if self._is_terminal_status(status):
                persist_archived_facts(namespace, run_id, job_name)
                try:
                    self._write_live_state(
                        namespace, job_name, logs, status, "db", truncated=truncated
                    )
                except Exception as exc:
                    logger.warning(
                        "run.live_state_write_failed",
                        run_name=job_name,
                        namespace=namespace,
                        step="final",
                        error=str(exc),
                    )
            return True
        except Exception:
            logger.exception("run.final_log_capture_failed", run_name=job_name, namespace=namespace)
            self._record_incomplete_output(job_name, namespace)
            return False

    def _record_incomplete_output(self, job_name: str, namespace: str) -> None:
        """Tell the user, in the run's own output, that its tail may be missing."""
        from sqlalchemy import select

        from tenant.models.Run import Run
        from tenant.services.run_log_capture import capture_event
        from tenant.services.run_termination import INCOMPLETE_OUTPUT_NOTICE

        try:
            with session_scope(namespace) as session:
                run_id = session.scalar(select(Run.id).where(Run.name == job_name))
                if run_id is None:
                    return
                capture_event(session, run_id, INCOMPLETE_OUTPUT_NOTICE, source="3-notice:")
                session.commit()
                logs, truncated = run_tail(session, run_id)
                status = session.scalar(select(Run.status).where(Run.id == run_id))
            self._write_live_state(
                namespace, job_name, logs, status or "unknown", "db", truncated=truncated
            )
        except Exception as exc:
            logger.warning(
                "run.incomplete_notice_failed",
                run_name=job_name,
                namespace=namespace,
                error=str(exc),
            )

    def _fail_run(
        self,
        job_name: str,
        namespace: str,
        user_id: str,
        play,
        message: str,
        status_code: int,
        reason: TerminationReason,
        *,
        target: RunTarget,
        exec_overrides: "RerunResolution | None",
        playbook_started: bool | None = False,
        reply: str | None = None,
    ) -> JobResult:
        """Record an already-failed Run and build the matching result.

        ``playbook_started=False`` when no Job can have been submitted; ``None``
        (unknown, stays billable) when one may exist.
        """
        self._persist_run(
            job_name,
            namespace,
            user_id,
            play,
            status="failed",
            message=message,
            target=target,
            playbook_started=playbook_started,
            exec_overrides=exec_overrides,
            termination_reason=reason,
        )
        return JobResult(
            reply or message, status_code, success=False, run_name=job_name, status="failed"
        )
