"""Shared types for the playbook runner and its mixins."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from tenant.services.run_state import is_terminal_status, normalize_run_status, write_live_state

if TYPE_CHECKING:
    from tenant.models.KubernetesManager import KubernetesManager
    from tenant.services.monitor_capacity import Reservation
    from tenant.services.rerun_resolver import RerunResolution
    from tenant.services.run_termination import TerminationReason


class CredentialDecryptionError(Exception):
    """Raised when a credential secret cannot be decrypted safely."""


@dataclass
class AnsibleCommandConfig:
    """Encapsulates all parameters needed to build an ansible-playbook command."""

    project_url: str
    branch: str
    playbook_path: str
    project_dir: str
    # A webhook's pushed commit, checked out after the clone ("" = the branch head)
    commit: str = ""
    has_environment: bool = False
    verbosity: int = 0
    check_mode: bool = False
    diff_mode: bool = False
    tags: str = ""
    skip_tags: str = ""
    limit: str = ""
    forks: int = 5
    become: bool = False
    connection_timeout: int = 30
    has_git_auth: bool = False
    vpn_wait: bool = False
    vpn_socks5: str | None = None
    has_launch_vars: bool = False
    has_survey: bool = False
    # One entry per vault credential: its vault ID, or "" for a lone unlabelled one
    vault_ids: list[str] = field(default_factory=list)
    # Galaxy / Automation Hub server requirements install from ("" = public Galaxy)
    galaxy_url: str = ""
    # SSO token endpoint for Red Hat's hosted Automation Hub ("" = none)
    galaxy_auth_url: str = ""
    has_galaxy_token: bool = False

    @property
    def has_vault(self) -> bool:
        return bool(self.vault_ids)


@dataclass(frozen=True)
class RunTarget:
    """Where a run executes.

    ``execution_target`` is the billing class — "tauto" (managed cluster, per second) or
    "customer" (an external runner) — and None when not resolved yet, which
    resolves like a play's "auto". ``runner_id``/``runner_name`` name the
    external runner of a "customer" run.
    """

    execution_target: str | None = None
    runner_id: int | None = None
    runner_name: str | None = None

    @classmethod
    def of(cls, run) -> "RunTarget":
        """The target a Run row (or any look-alike) recorded."""
        return cls(
            getattr(run, "execution_target", None),
            getattr(run, "runner_id", None),
            getattr(run, "runner_name", None),
        )


@dataclass
class JobResult:
    """Result of a job submission."""

    message: str
    status_code: int
    success: bool = True
    run_name: str | None = None
    status: str | None = None


class RunnerBase:
    """State and helpers every runner mixin relies on.

    The ``TYPE_CHECKING`` stubs declare methods one mixin calls on another, so
    each mixin type-checks on its own; ``PlaybookRunner`` provides them all.
    """

    _kube_manager: "KubernetesManager | None"
    _monitor_reservation: "Reservation | None"
    _cleanup_reservation: "Reservation | None"
    _runner_claim: int | None  # runner slot held until the Run row exists
    _network_claim: int | None  # exclusive VPN network held until the Run row exists

    _normalize_run_status = staticmethod(normalize_run_status)
    _is_terminal_status = staticmethod(is_terminal_status)
    _write_live_state = staticmethod(write_live_state)

    if TYPE_CHECKING:

        def _init_kube_manager(
            self, namespace: str, target: RunTarget = RunTarget()
        ) -> "KubernetesManager | None": ...

        def _cleanup_resources(
            self,
            job_name: str,
            namespace: str,
            vpn_cleanup_token: str | None = None,
            vpn_network_type: str | None = None,
            vpn_network_config: dict | None = None,
        ): ...

        def _capture_final_logs(self, job_name: str, namespace: str) -> bool: ...

        def _cleanup_unless_monitored(
            self, job_name: str, namespace: str, target: RunTarget
        ) -> None: ...

        def _cleanup_with_artifacts(self, job_name: str, namespace: str, artifacts) -> None: ...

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
            termination_reason: "TerminationReason | None" = None,
        ): ...
