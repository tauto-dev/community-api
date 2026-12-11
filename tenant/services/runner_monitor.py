"""Background monitoring of a running Job: poll, persist logs and status, clean up."""

import time
from typing import TYPE_CHECKING

from structlog.contextvars import bind_contextvars, unbind_contextvars

from shared.cache.client import get_redis
from shared.database.session import session_scope
from shared.observability.logging import get_logger
from tenant.models.KubernetesManager import JobObservation, KubernetesConnectionError
from tenant.services.monitor_admission import capacity_error
from tenant.services.run_log_archive import LIVE_LOG_BYTES, run_tail
from tenant.services.run_log_capture import capture_event_for_run, capture_observation
from tenant.services.run_monitor_heartbeat import RUN_MONITOR_POLL_INTERVAL_SECONDS
from tenant.services.run_state import persist_run_state, run_log_key, run_status_key
from tenant.services.run_termination import (
    TerminationReason,
    build_termination_notice,
    build_timeout_notice,
    reason_from_k8s,
)
from tenant.services.run_timeout import (
    append_log_notice,
    get_job_timeout_seconds,
    is_timeout_reason,
)
from tenant.services.runner_types import JobResult, RunnerBase, RunTarget

if TYPE_CHECKING:
    from tenant.services.rerun_resolver import RerunResolution
    from tenant.services.run_preflight import PreflightArtifacts

logger = get_logger(__name__)

# Consecutive failed polls tolerated before a run is failed as MONITOR_ERROR.
MAX_CONSECUTIVE_POLL_FAILURES = 3


class MonitorMixin(RunnerBase):
    def _start_log_streaming(
        self,
        job_name: str,
        namespace: str,
        user_id: str,
        play,
        max_execution_time: int,
        target: RunTarget | None = None,
        vpn_container_name: str | None = None,
        vpn_cleanup_token: str | None = None,
        exec_overrides: "RerunResolution | None" = None,
        artifacts: "PreflightArtifacts | None" = None,
    ) -> JobResult:
        """Persist the Run entry and start async log collection.

        ``artifacts`` carry the VPN teardown details: if persisting fails there
        is no Run row to look them up from, and the minted credential would leak.
        """
        try:
            self._persist_run(
                job_name,
                namespace,
                user_id,
                play,
                target=target,
                vpn_cleanup_token=vpn_cleanup_token,
                exec_overrides=exec_overrides,
            )
        except Exception:
            # Do not tear down a Job that another replica has already adopted.
            reservation = getattr(self, "_monitor_reservation", None)
            if reservation is None or reservation.active():
                if artifacts is not None:
                    self._cleanup_with_artifacts(job_name, namespace, artifacts)
                else:
                    self._cleanup_resources(job_name, namespace)
            raise

        from tenant.services import playbook_runner

        monitor_started = playbook_runner.start_run_monitor(
            namespace,
            job_name,
            runner=self,
            max_execution_time=max_execution_time,
            vpn_container_name=vpn_container_name,
        )
        if not monitor_started:
            reservation = getattr(self, "_monitor_reservation", None)
            if reservation is None or reservation.active():
                self._cleanup_resources(job_name, namespace)
                persist_run_state(
                    namespace,
                    job_name,
                    "Monitor could not start",
                    "failed",
                    termination_reason=TerminationReason.SUBMISSION_FAILED,
                )
            raise capacity_error()

        return JobResult(
            "Job submitted and log collection started",
            202,
            run_name=job_name,
            status="running",
        )

    def _stream_logs(
        self,
        job_name: str,
        namespace: str,
        pod_name: str | None,
        max_execution_time: int,
        vpn_container_name: str | None = None,
    ):
        """
        Poll Kubernetes for job logs and update the Run record.

        Runs in a background thread via asyncio.run_in_executor.
        """

        timeout = max_execution_time or get_job_timeout_seconds()
        start_time = time.time()
        reservation = getattr(self, "_monitor_reservation", None)

        def owned():
            return reservation is None or reservation.active()

        # Every event this thread logs (capture, state, cleanup) now carries
        # the run — pool threads have no request context to inherit it from.
        bind_contextvars(run_name=job_name, namespace=namespace)
        try:
            # Inside the try on purpose: an early return here used to skip the
            # `finally` below, leaving the monitor claim held and the run's
            # resources uncleaned until the heartbeat TTL expired.
            if not owned():
                return
            if not self._kube_manager:
                logger.error("run.monitor_start_failed", reason="no kubernetes client")
                return
            self._kube_manager.event_sink = lambda line: (
                capture_event_for_run(namespace, job_name, line) if owned() else None
            )
            logger.info("run.monitor_started", timeout_s=timeout)

            poll_failures = 0
            while True:
                time.sleep(RUN_MONITOR_POLL_INTERVAL_SECONDS)
                if not owned():
                    return

                # Stop polling as soon as another writer (user cancel,
                # reconciler) already finalized the run.
                try:
                    live_status = get_redis().get(run_status_key(namespace, job_name))
                    if live_status and self._is_terminal_status(
                        live_status.decode("utf-8")  # type: ignore[union-attr]
                    ):
                        break
                except Exception:  # noqa: BLE001
                    pass  # Redis down — keep monitoring via the cluster

                elapsed = time.time() - start_time
                if elapsed >= timeout:
                    logger.warning("run.timed_out", timeout_s=timeout)
                    timeout_logs = build_timeout_notice(
                        TerminationReason.EXECUTION_TIMEOUT, timeout
                    )
                    try:
                        redis = get_redis()
                        existing = redis.getrange(
                            run_log_key(namespace, job_name), -LIVE_LOG_BYTES, -1
                        )
                        timeout_logs = append_log_notice(
                            existing.decode(errors="ignore") if existing else "",  # type: ignore[union-attr]
                            timeout_logs,
                        )
                    except Exception:
                        pass
                    if not owned():
                        return
                    persist_run_state(
                        namespace,
                        job_name,
                        timeout_logs,
                        "failed",
                        "cluster",
                        termination_reason=TerminationReason.EXECUTION_TIMEOUT,
                    )
                    break

                try:
                    observation: JobObservation = self._kube_manager.get_job_observation(
                        job_name,
                        namespace,
                        pod_name,
                    )
                    if not owned():
                        return
                    pod_name = observation.pod_name or pod_name
                    status = self._normalize_run_status(observation.phase)

                    capture_observation(
                        namespace, job_name, self._kube_manager, observation, vpn_container_name
                    )
                    from sqlalchemy import select

                    from tenant.models.Run import Run

                    with session_scope(namespace) as session:
                        run_id = session.scalar(select(Run.id).where(Run.name == job_name))
                        logs = run_tail(session, run_id)[0] if run_id is not None else ""

                    observed_reason = (
                        reason_from_k8s(observation.reason) if status == "failed" else None
                    )
                    if status == "failed" and is_timeout_reason(observation.reason):
                        observed_reason = TerminationReason.EXECUTION_TIMEOUT
                        logs = append_log_notice(
                            logs,
                            build_timeout_notice(TerminationReason.EXECUTION_TIMEOUT, timeout),
                        )
                    elif observed_reason is not None:
                        logs = append_log_notice(
                            logs, build_termination_notice(observed_reason, observation.reason)
                        )

                    if not owned():
                        return
                    persist_run_state(
                        namespace,
                        job_name,
                        logs or "",
                        status,
                        observation.log_source,
                        termination_reason=observed_reason,
                    )
                    poll_failures = 0

                    if observation.terminal or self._is_terminal_status(status):
                        break

                except KubernetesConnectionError:
                    logger.warning("run.cluster_lost")
                    _logs = build_termination_notice(
                        TerminationReason.CLUSTER_LOST,
                        "Lost connection to the Kubernetes cluster while monitoring this run.",
                    )
                    try:
                        existing = get_redis().getrange(
                            run_log_key(namespace, job_name), -LIVE_LOG_BYTES, -1
                        )
                        _logs = append_log_notice(
                            existing.decode("utf-8", errors="ignore") if existing else "",  # type: ignore[union-attr]
                            _logs,
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    if not owned():
                        return
                    persist_run_state(
                        namespace,
                        job_name,
                        _logs,
                        "failed",
                        "cluster",
                        termination_reason=TerminationReason.CLUSTER_LOST,
                    )
                    break
                except Exception as e:
                    # One bad poll (a database blip, an odd answer from the
                    # cluster) must not fail a healthy run and delete its Job
                    # while the playbook is still working. Give up only after
                    # several in a row; a good poll resets the count, and the
                    # execution timeout above still applies meanwhile.
                    poll_failures += 1
                    if poll_failures >= MAX_CONSECUTIVE_POLL_FAILURES:
                        raise
                    logger.warning("run.monitor_poll_failed", attempt=poll_failures, error=str(e))

        except Exception as e:
            if not owned():
                return
            # The details stay in our logs; the user gets a clear notice, not
            # a raw exception dressed up as a cluster error.
            logger.exception("run.monitor_crashed", error=str(e))
            persist_run_state(
                namespace,
                job_name,
                build_termination_notice(
                    TerminationReason.MONITOR_ERROR,
                    "Tauto hit an internal error while monitoring this run; the playbook "
                    "may still have finished — check the hosts before re-running.",
                ),
                "failed",
                termination_reason=TerminationReason.MONITOR_ERROR,
                preserve_logs=True,
            )
        finally:
            # Shutdown and ownership loss leave the Job available for adoption.
            try:
                if owned():
                    self._cleanup_resources(job_name, namespace)
            finally:
                unbind_contextvars("run_name", "namespace")
