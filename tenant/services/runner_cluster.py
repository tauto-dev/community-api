"""Kubernetes side of a run: which cluster, and the Job's resources."""

import json
from uuid import uuid4

from shared.database.session import session_scope
from shared.observability.logging import get_logger
from tenant.models.KubernetesManager import KubernetesConnectionError, KubernetesManager
from tenant.services import vpn_hook
from tenant.services.ansible_command import SURVEY_FILE, vault_pass_key
from tenant.services.kubernetes_config import (
    client_for_runner,
    get_kubernetes_client_for_tenant,
    resolve_base_app_cluster_client,
)
from tenant.services.run_cleanup import delete_run_resources
from tenant.services.run_monitor_heartbeat import claim_run_monitor, clear_run_monitor
from tenant.services.run_preflight import PreflightArtifacts
from tenant.services.runner_lookup import get_runner
from tenant.services.runner_scheduling import schedule_target
from tenant.services.runner_types import JobResult, RunnerBase, RunTarget
from tenant.services.vpn_proxy import _render_vpn_proxy_script

logger = get_logger(__name__)


class ClusterMixin(RunnerBase):
    def _init_kube_manager(
        self, namespace: str, target: RunTarget = RunTarget()
    ) -> KubernetesManager | None:
        """Initialize a KubernetesManager for the cluster ``target`` names.

        Raises ValueError when the target's runner no longer exists; returns
        None when the cluster cannot be reached or configured.
        """
        try:
            api_client = self._resolve_kube_client(namespace, target)
            if api_client is None:
                return None
            return KubernetesManager(api_client=api_client)
        except ValueError:
            # Runner gone — the caller surfaces the message.
            raise
        except KubernetesConnectionError as e:
            logger.error("run.cluster_connect_failed", error=e)
            return None
        except Exception as e:
            logger.error("run.cluster_connect_failed", error=e)
            return None

    @staticmethod
    def _resolve_kube_client(namespace: str, target: RunTarget):
        """Return the ApiClient of the cluster a run executes (or executed) on.

        A recorded runner is used even when since disabled — a run that is
        already there must still be monitored, cancelled and cleaned up there.
        Returns None when the target is the managed cluster and it is
        not configured; callers handle the None case.
        """
        if target.execution_target == "tauto":
            return resolve_base_app_cluster_client()
        if target.runner_id is not None:
            runner = get_runner(namespace, target.runner_id)
            if runner is None:
                raise ValueError(f"Runner '{target.runner_name}' no longer exists.")
            return client_for_runner(runner)
        # Nothing recorded (row predates runners, or not resolved yet): "auto".
        return get_kubernetes_client_for_tenant(namespace)

    _resolve_target = staticmethod(schedule_target)

    def _target_for_play(self, namespace: str, play, job_name: str) -> tuple[RunTarget, str | None]:
        """The play's target, or ("customer", error) when no runner is usable —
        the caller records that as a failed run. A full runner raises 503."""
        run_on = getattr(play, "run_on", "auto") or "auto"
        try:
            target = self._resolve_target(
                namespace, run_on, getattr(play, "runner_id", None), job_name
            )
        except ValueError as e:
            return RunTarget("customer"), str(e)
        self._runner_claim = target.runner_id
        self._network_claim = vpn_hook.reserve_network(
            namespace, job_name, getattr(play, "connected_network", None)
        )
        return target, None

    def _ensure_namespace_and_no_duplicate(self, job_name: str, namespace: str) -> bool:
        """Create K8s namespace if needed and verify job doesn't already exist."""
        assert self._kube_manager is not None
        ns_ok, _, _ = self._kube_manager.create_namespace(namespace)
        if not ns_ok:
            return False
        exists, _, _ = self._kube_manager.does_job_exist(job_name, namespace)
        return not exists

    def _create_job_resources(
        self,
        job_name: str,
        namespace: str,
        play,
        git_credentials_line: str | None,
        artifacts: PreflightArtifacts,
        survey_values: dict | None = None,
    ) -> bool:
        """Create the env ConfigMap and the inventory/git/SSH Secrets for the job.

        The inventory is a Secret (not a ConfigMap): it carries decrypted host
        passwords and key paths.
        """
        assert self._kube_manager is not None
        kube_manager = self._kube_manager
        env_data = {"env.yml": play.environment or ""}
        launch_vars = getattr(play, "launch_vars", "")
        if launch_vars:
            env_data["launch.yml"] = launch_vars
        if artifacts.vpn_socks5:
            env_data["vpn-proxy.sh"] = _render_vpn_proxy_script(artifacts.vpn_socks5)

        env_ok, _, _ = kube_manager.create_configmap(f"{job_name}-env", namespace, env_data)
        if not env_ok:
            return False

        created_secrets: list[str] = []

        def _rollback() -> None:
            kube_manager.delete_configmap(f"{job_name}-env", namespace)
            for secret_name in created_secrets:
                kube_manager.delete_secret(secret_name, namespace)

        secrets_to_create: list[tuple[str, dict[str, str]]] = [
            (f"{job_name}-inventory", {"inventory.json": artifacts.inventory_json}),
        ]
        if artifacts.ssh_key_files:
            secrets_to_create.append((f"{job_name}-ssh-keys", artifacts.ssh_key_files))
        if artifacts.vault_secrets:
            secrets_to_create.append(
                (
                    f"{job_name}-vault",
                    {
                        vault_pass_key(i): password
                        for i, (_, password) in enumerate(artifacts.vault_secrets)
                    },
                )
            )
        if artifacts.galaxy_token:
            secrets_to_create.append((f"{job_name}-galaxy", {"token": artifacts.galaxy_token}))
        if survey_values:
            # A Secret, not the env ConfigMap: answers can be secrets. JSON is YAML.
            secrets_to_create.append(
                (f"{job_name}-survey", {SURVEY_FILE: json.dumps(survey_values)})
            )
        if git_credentials_line:
            secrets_to_create.append(
                (f"{job_name}-git-auth", {".git-credentials": git_credentials_line})
            )

        for secret_name, data in secrets_to_create:
            ok, _, _ = kube_manager.create_secret(secret_name, namespace, data)
            if not ok:
                _rollback()
                return False
            created_secrets.append(secret_name)

        return True

    def _cleanup_resources(
        self,
        job_name: str,
        namespace: str,
        vpn_cleanup_token: str | None = None,
        vpn_network_type: str | None = None,
        vpn_network_config: dict | None = None,
    ):
        """Delete ConfigMaps, Secrets (including VPN), the Kubernetes Job, and
        revoke any ephemeral VPN credential minted for this run.

        vpn_cleanup_token/vpn_network_type/vpn_network_config are only needed
        when no Run row exists yet for job_name (job/secret creation failed
        before _persist_run ran) — otherwise they're looked up from the Run.
        """
        # Capture first (it needs the pods), but its failure only costs output:
        # revocation and deletion always run — nothing retries a finished run.
        captured = self._capture_final_logs(job_name, namespace) if self._kube_manager else True
        self._revoke_vpn_key(
            job_name, namespace, vpn_cleanup_token, vpn_network_type, vpn_network_config
        )
        failed = (
            delete_run_resources(self._kube_manager, job_name, namespace)
            if self._kube_manager
            else ["kubernetes client unavailable"]
        )
        log = logger.warning if failed or not captured else logger.info
        log(
            "run.cleanup_completed",
            run_name=job_name,
            namespace=namespace,
            logs_captured=captured,
            failed=failed,
        )

    def _cleanup_unless_monitored(self, job_name: str, namespace: str, target: RunTarget) -> None:
        """Full cleanup of a finished run nobody else will clean — best-effort.

        A live monitor (it holds the run's claim; Redis unreachable counts as
        held) runs its own cleanup, and two concurrent cleanups race each other
        into a false "Output incomplete". Then only the VPN credential is
        revoked here, which is idempotent.
        """
        owner = uuid4().bytes
        if not claim_run_monitor(namespace, job_name, owner):
            try:
                self._revoke_vpn_key(job_name, namespace, None, None, None)
            except Exception as e:
                logger.warning("run.vpn_revoke_failed", run_name=job_name, error=str(e))
            return
        try:
            self._kube_manager = self._init_kube_manager(namespace, target)
            self._cleanup_resources(job_name, namespace)
        except Exception as e:
            logger.warning("run.cleanup_failed", run_name=job_name, error=str(e))
        finally:
            clear_run_monitor(namespace, job_name, owner)

    def _revoke_vpn_key(
        self,
        job_name: str,
        namespace: str,
        token: str | None,
        network_type: str | None,
        network_config: dict | None,
    ) -> None:
        """Best-effort teardown of everything a run left with its VPN provider:
        the ephemeral credential minted for it and any per-run node it
        registered (e.g. the Tailscale sidecar's device)."""
        if token is None or network_type is None:
            token, network_type, network_config = self._lookup_vpn_cleanup_info(job_name, namespace)
        if not token or not network_type:
            return
        try:
            if (vpn := vpn_hook.backend()) is None:
                return
            vpn.cleanup_ephemeral(network_type, token, network_config or {}, job_name)
        except Exception as e:
            logger.warning("run.vpn_revoke_failed", job_name=job_name, error=e)

    @staticmethod
    def _lookup_vpn_cleanup_info(
        job_name: str, namespace: str
    ) -> tuple[str | None, str | None, dict | None]:
        """Read the Run row's vpn_cleanup_token and its network's type/config."""
        import json

        from tenant.models.Run import Run

        try:
            with session_scope(namespace) as session:
                run = session.query(Run).filter_by(name=job_name).first()
                if not run or not run.vpn_cleanup_token:
                    return None, None, None
                if run.play is not None:
                    network = getattr(run.play, "connected_network", None)
                elif run.inventory_source_id is not None:
                    # An inventory sync: the network is its source's.
                    from tenant.models.InventorySource import InventorySource

                    source = session.get(InventorySource, run.inventory_source_id)
                    network = source.connected_network if source else None
                else:
                    network = None
                if not network:
                    return None, None, None
                return run.vpn_cleanup_token, str(network.type), json.loads(network.config)
        except Exception as e:
            logger.warning("run.vpn_revoke_failed", job_name=job_name, error=e)
            return None, None, None

    def _cleanup_with_artifacts(
        self, job_name: str, namespace: str, artifacts: PreflightArtifacts
    ) -> None:
        """Clean up a job that failed before its Run row (and VPN token) was persisted."""
        self._cleanup_resources(
            job_name,
            namespace,
            vpn_cleanup_token=artifacts.vpn_cleanup_token,
            vpn_network_type=artifacts.vpn_network_type,
            vpn_network_config=artifacts.vpn_network_config,
        )

    def _create_vpn_secrets(
        self, job_name: str, namespace: str, artifacts: PreflightArtifacts
    ) -> JobResult | None:
        """Create the VPN sidecar's secrets; return a failure result or None."""
        assert self._kube_manager is not None and artifacts.vpn_attachment is not None
        for secret in artifacts.vpn_attachment.secrets_to_create:
            ok, msg, code = self._kube_manager.create_secret(
                secret["name"], namespace, secret["data"]
            )
            if not ok:
                self._cleanup_with_artifacts(job_name, namespace, artifacts)
                return JobResult(msg, code, success=False, run_name=job_name)
        return None
