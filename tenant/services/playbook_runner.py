"""
PlaybookRunner Service

Handles Ansible playbook execution via Kubernetes Jobs. The class is composed
of one mixin per concern:

- ``runner_inputs``: validating a play's execution inputs
- ``ansible_command``: the Job's shell command and volume mounts
- ``runner_cluster``: cluster selection and the Job's Kubernetes resources
- ``runner_persistence``: the Run row, provenance snapshots, final log capture
- ``runner_monitor``: background log streaming
- ``runner_cancel``: stopping a run

Run state shared with the reconciler lives in ``run_state``; log parsing for
billing in ``run_log_parsing``.
"""

from functools import partial
from typing import TYPE_CHECKING

from fastapi import HTTPException

from shared.observability.logging import get_logger
from tenant.services import vpn_hook
from tenant.services.ansible_command import AnsibleCommandMixin
from tenant.services.ansible_images import resolve_ansible_image, runner_image_problem
from tenant.services.monitor_admission import MONITORS, admitted_run, capacity_error
from tenant.services.run_claims import releases_run_claims
from tenant.services.run_overrides import (
    RunOverrides,
    locked_message,
    locked_overrides,
    with_overrides,
)
from tenant.services.run_preflight import PreflightError, run_preflight
from tenant.services.run_runtime import runner_runtime_class
from tenant.services.run_termination import TerminationReason
from tenant.services.run_timeout import get_job_timeout_seconds
from tenant.services.runner_cancel import CancelMixin
from tenant.services.runner_cluster import ClusterMixin
from tenant.services.runner_inputs import RunInputMixin
from tenant.services.runner_monitor import MonitorMixin
from tenant.services.runner_persistence import PersistenceMixin
from tenant.services.runner_types import JobResult, RunTarget
from tenant.services.survey import SurveyError, survey_vars

if TYPE_CHECKING:
    from tenant.services.rerun_resolver import RerunResolution

logger = get_logger(__name__)


def start_run_monitor(
    namespace: str,
    job_name: str,
    *,
    runner: MonitorMixin | None = None,
    target: RunTarget = RunTarget(),
    pod_name: str | None = None,
    max_execution_time: int | None = None,
    vpn_container_name: str | None = None,
) -> bool:
    """Submit reserved work; adoption atomically claims only within local capacity."""
    reservation = getattr(runner, "_monitor_reservation", None)
    owns_reservation = reservation is None
    if reservation is None:
        reservation = MONITORS.reserve(namespace, job_name)
    if reservation is None:
        return False
    try:
        if runner is None:
            runner = PlaybookRunner()
            runner._kube_manager = runner._init_kube_manager(namespace, target)
        runner._monitor_reservation = reservation
        if runner._kube_manager is None:
            return False
        reservation.submit(
            runner._stream_logs,
            job_name,
            namespace,
            pod_name,
            max_execution_time or get_job_timeout_seconds(),
            vpn_container_name,
            release_on_failure=owns_reservation,
        )
        return True
    except Exception:
        logger.exception("run.monitor_start_failed", namespace=namespace, job_name=job_name)
        return False
    finally:
        if owns_reservation and not reservation.submitted:
            reservation.release()


class PlaybookRunner(
    RunInputMixin,
    AnsibleCommandMixin,
    ClusterMixin,
    PersistenceMixin,
    MonitorMixin,
    CancelMixin,
):
    """Service responsible for executing Ansible playbooks as Kubernetes Jobs."""

    def __init__(self, vpn_adapter=None) -> None:
        self._kube_manager = None
        # Set by admitted_run/admitted_cleanup (monitor_admission.py) or
        # start_run_monitor before the reserved work actually runs.
        self._monitor_reservation = None
        self._cleanup_reservation = None
        # This launch's RunOverrides; _persist_run stores them on the Run row.
        self._launch: RunOverrides | None = None
        # None in the community edition, which has no connected networks.
        self._vpn_adapter = vpn_adapter if vpn_adapter is not None else vpn_hook.default_adapter()

    @admitted_run
    @releases_run_claims
    def run(
        self,
        play,
        fernet_key: str,
        job_name: str,
        namespace: str,
        user_id: str,
        exec_overrides: "RerunResolution | None" = None,
        launch: "RunOverrides | None" = None,
    ) -> JobResult:
        """
        Launch a Kubernetes Job for the given Play.

        ``launch``: launch-time overrides (extra vars, limit, tags, modes),
        recorded on the Run row so a rerun replays them.

        ``play`` may be detached (attributes are only read).

        Args:
            exec_overrides: Set only for a rerun. Supplies a pinned, snapshot-derived
                stand-in for ``play`` so the job executes against the resources the
                original run used rather than their current state (see
                ``tenant/services/rerun_resolver``). ``play`` itself still flows
                through unchanged, because the new Run row must stay attached to
                the real, live Play.
        """
        # Execution inputs come from exec_play; only the Run row's own
        # bookkeeping keeps using `play`.
        base_play = exec_overrides.exec_play if exec_overrides else play
        # Locks come from the play as it is now, also on a rerun of an old run.
        locked = locked_overrides(getattr(play, "locked_launch_options", None), base_play, launch)
        if locked:
            return JobResult(locked_message(locked), 422, success=False)
        # The survey too comes from the play as it is now.
        try:
            survey_values = survey_vars(
                getattr(play, "survey", None), launch.survey_answers if launch else None
            )
        except SurveyError as e:
            return JobResult(str(e), 422, success=False)
        exec_play = with_overrides(base_play, launch)
        self._launch = launch
        # The mode the job really runs in (saved play, rerun snapshot or override)
        self._check_mode = bool(getattr(exec_play, "check_mode", False))

        if not exec_play.project:
            return JobResult("Missing associated project", 404, success=False)

        prepared = self._build_run_config(exec_play, fernet_key, namespace)
        if isinstance(prepared, JobResult):
            return prepared
        config, git_credentials_line = prepared
        config.has_survey = bool(survey_values)

        target, target_error = self._target_for_play(namespace, exec_play, job_name)
        fail = partial(
            self._fail_run,
            job_name,
            namespace,
            user_id,
            play,
            target=target,
            exec_overrides=exec_overrides,
        )

        # Set once the run's ConfigMap/Secrets exist: a crash after that point
        # must delete them — no monitor will ever run this run's cleanup.
        created_artifacts = None
        try:
            try:
                if target_error:
                    raise ValueError(target_error)
                self._kube_manager = self._init_kube_manager(namespace, target)
            except ValueError as e:
                # No usable runner, or the chosen one was deleted meanwhile
                return fail(str(e), 422, TerminationReason.CLUSTER_UNREACHABLE)
            if not self._kube_manager:
                return fail(
                    "Failed to connect to Kubernetes cluster",
                    503,
                    TerminationReason.CLUSTER_UNREACHABLE,
                )

            if image_problem := runner_image_problem(getattr(exec_play, "ansible_version", "")):
                return fail(image_problem, 503, TerminationReason.IMAGE_PULL_FAILED)

            # Preflight: every bound resource must validate BEFORE any Kubernetes
            # resource exists — a run must never start with a failing binding.
            try:
                artifacts = run_preflight(
                    exec_play, namespace, fernet_key, job_name, self._vpn_adapter
                )
            except PreflightError as e:
                logger.warning(
                    "run.preflight_failed",
                    run_name=job_name,
                    namespace=namespace,
                    status=e.status_code,
                    message=e.message,
                )
                return fail(e.message, e.status_code, TerminationReason.PREFLIGHT_FAILED)

            if not self._ensure_namespace_and_no_duplicate(job_name, namespace):
                return JobResult(
                    "Job already exists or namespace creation failed",
                    400,
                    success=False,
                    run_name=job_name,
                )
            if not self._create_job_resources(
                job_name, namespace, exec_play, git_credentials_line, artifacts, survey_values
            ):
                return JobResult(
                    "Failed to create job resources", 500, success=False, run_name=job_name
                )
            created_artifacts = artifacts

            # VPN sidecar attachment (pre-built and validated in preflight)
            vpn_attachment = artifacts.vpn_attachment
            vpn_container_name = None
            if vpn_attachment is not None:
                vpn_failure = self._create_vpn_secrets(job_name, namespace, artifacts)
                if vpn_failure is not None:
                    return vpn_failure
                vpn_container_name = f"{job_name}-vpn"
                config.vpn_wait = vpn_attachment.vpn_wait
                config.vpn_socks5 = artifacts.vpn_socks5

            command, volumes = self._command_and_volumes(job_name, config, artifacts)
            image = resolve_ansible_image(getattr(exec_play, "ansible_version", ""))
            runtime_class = runner_runtime_class(target.execution_target, vpn_attachment)
            max_execution_time = get_job_timeout_seconds()

            # admitted_run (monitor_admission.py) always sets this before calling
            # the wrapped method — guaranteed non-None here.
            assert self._monitor_reservation is not None
            if not self._monitor_reservation.active():
                self._cleanup_with_artifacts(job_name, namespace, artifacts)
                raise capacity_error()
            success, message, code = self._kube_manager.create_job(
                job_name,
                namespace,
                image,
                command,
                "Never",
                volumes,
                max_execution_time,
                sidecar_containers=[vpn_attachment.sidecar_container] if vpn_attachment else None,
                extra_volumes=vpn_attachment.extra_volumes if vpn_attachment else None,
                extra_main_mounts=vpn_attachment.extra_main_mounts if vpn_attachment else None,
                runtime_class=runtime_class,
            )
            if not success:
                self._cleanup_with_artifacts(job_name, namespace, artifacts)
                return JobResult(message, code, success=False, run_name=job_name)
            logger.info(
                "run.submitted",
                run_name=job_name,
                namespace=namespace,
                run_on=getattr(exec_play, "run_on", "auto"),
                execution_target=target.execution_target,
                runner=target.runner_name,
                vpn=vpn_container_name is not None,
                runtime=runtime_class or "default",
                timeout_s=max_execution_time,
            )

        except HTTPException:
            # Duplicate run name from one of the failure-path _persist_run
            # calls above — surface it instead of retrying the same insert.
            raise
        except Exception:
            logger.exception("run.submit_crashed", run_name=job_name, namespace=namespace)
            if created_artifacts is not None:
                try:
                    self._cleanup_with_artifacts(job_name, namespace, created_artifacts)
                except Exception as exc:  # noqa: BLE001 — still mark the run failed
                    logger.warning(
                        "run.cleanup_failed", run_name=job_name, namespace=namespace, error=str(exc)
                    )
            return fail(
                "Error during job creation; see server logs.",
                500,
                TerminationReason.SUBMISSION_FAILED,
                playbook_started=None,
                reply="Job submission failed during setup",
            )

        return self._start_log_streaming(
            job_name,
            namespace,
            user_id,
            play,
            max_execution_time,
            target=target,
            vpn_container_name=vpn_container_name,
            vpn_cleanup_token=vpn_attachment.cleanup_token if vpn_attachment else None,
            exec_overrides=exec_overrides,
            artifacts=artifacts,
        )
