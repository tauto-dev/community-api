"""Creating, finding and deleting runner Jobs."""

import re
from time import sleep, time
from typing import Any

from kubernetes import client

from shared.observability.logging import get_logger

# from kubernetes import watch
from tenant.models.k8s_types import (
    MONITOR_REQUEST_TIMEOUT,
    K8sBase,
)

logger = get_logger(__name__)


class JobsMixin(K8sBase):
    def create_job(
        self,
        job_name,
        namespace,
        image,
        command,
        restart_policy,
        configmap_volumes=None,
        active_deadline_seconds=3600,
        sidecar_containers: list[dict] | None = None,
        extra_volumes: list[dict] | None = None,
        extra_main_mounts: list[dict] | None = None,
        runtime_class: str | None = None,
    ):
        """
        Create a Kubernetes Job with optional ConfigMap volumes and VPN sidecar.

        runtime_class names the pod's RuntimeClass (gVisor on the managed
        cluster, see tenant/services/run_runtime.py); None keeps the node default.
        """
        volume_mounts: list[Any] = []
        volumes: list[Any] = []

        # The root filesystem is read-only: the run writes only to these
        # (clone dir, ~/.ansible, ~/.ssh, git credential copy; ansible and
        # VPN proxy temp files). Sized like the tenant LimitRange default;
        # listed first so the subPath mounts below land on top of them.
        for name, path in (("home", "/home/ansible"), ("tmp", "/tmp")):  # nosec B108 — the pod's own emptyDir mount path, not a host temp file
            volume_mounts.append(client.V1VolumeMount(name=name, mount_path=path))
            volumes.append(
                client.V1Volume(
                    name=name, empty_dir=client.V1EmptyDirVolumeSource(size_limit="1Gi")
                )
            )

        if configmap_volumes:
            for vol in configmap_volumes:
                source_type = vol.get("source_type", "configmap")
                volume_mounts.append(
                    client.V1VolumeMount(
                        name=vol["name"],
                        mount_path=vol["mount_path"],
                        sub_path=vol.get("sub_path"),
                        read_only=True,
                    )
                )
                if source_type == "secret":
                    volumes.append(
                        client.V1Volume(
                            name=vol["name"],
                            secret=client.V1SecretVolumeSource(
                                secret_name=vol["secret_name"],
                                default_mode=vol.get("default_mode"),
                            ),
                        )
                    )
                else:
                    volumes.append(
                        client.V1Volume(
                            name=vol["name"],
                            config_map=client.V1ConfigMapVolumeSource(name=vol["configmap_name"]),
                        )
                    )

        if extra_main_mounts:
            volume_mounts.extend(extra_main_mounts)
        if extra_volumes:
            volumes.extend(extra_volumes)

        main_container: dict = {
            "name": job_name,
            "image": image,
            "command": command,
            "securityContext": {
                "allowPrivilegeEscalation": False,
                "runAsNonRoot": True,
                "runAsUser": 1000,
                "runAsGroup": 1000,
                "readOnlyRootFilesystem": True,
                "capabilities": {"drop": ["ALL"]},
                "seccompProfile": {"type": "RuntimeDefault"},
            },
        }
        if volume_mounts:
            main_container["volumeMounts"] = volume_mounts
        if runtime_class:
            # gVisor's sentry spends CPU inside the pod's quota: at the
            # LimitRange default of 1 CPU it throttles the playbook (kind
            # bench: 20s at 1 CPU, 16s at 2). The request is set too, at the
            # LimitRange default, or Kubernetes would copy the limit into it.
            main_container["resources"] = {"requests": {"cpu": "100m"}, "limits": {"cpu": "2"}}

        all_containers = [main_container] + (sidecar_containers or [])

        manifest: dict[str, Any] = {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": job_name},
            "spec": {
                "template": {
                    "metadata": {"name": job_name},
                    "spec": {
                        "containers": all_containers,
                        # fsGroup 1000: Secret files are root-owned, so without it
                        # the run user cannot read SSH keys or the vault password.
                        "securityContext": {
                            "seccompProfile": {"type": "RuntimeDefault"},
                            "fsGroup": 1000,
                        },
                        "automountServiceAccountToken": False,
                        "restartPolicy": restart_policy,
                        "terminationGracePeriodSeconds": 30,
                    },
                },
                "backoffLimit": 0,
                "completions": 1,
                "parallelism": 1,
                "activeDeadlineSeconds": active_deadline_seconds,
                # Safety net only: cleanup deletes the Job right after the run.
                # 24h outlasts log capture and reconciler adoption windows.
                "ttlSecondsAfterFinished": 86400,
            },
        }

        if volumes:
            manifest["spec"]["template"]["spec"]["volumes"] = volumes
        if runtime_class:
            manifest["spec"]["template"]["spec"]["runtimeClassName"] = runtime_class

        try:
            self.batchv1_api.create_namespaced_job(namespace=namespace, body=manifest)
        except client.ApiException as e:
            return False, e.body, e.status

        return True, "Job successfully created", 201

    def does_job_exist(self, job_name, namespace):
        try:
            self.batchv1_api.read_namespaced_job(
                job_name, namespace, _request_timeout=MONITOR_REQUEST_TIMEOUT
            )
        except client.ApiException as e:
            return False, e.body, e.status

        return True, "job already exist", 200

    def delete_job(self, job_name, namespace):
        # 30s gives Ansible time to finish the in-flight task on SIGTERM
        # before the pod is SIGKILLed.
        template = client.V1DeleteOptions(propagation_policy="Foreground", grace_period_seconds=30)
        try:
            self.batchv1_api.delete_namespaced_job(
                name=job_name, namespace=namespace, body=template
            )
        except client.ApiException as e:
            # Treat not-found as already clean (cleanup may run twice).
            if e.status != 404:
                return False, e.body, e.status

        return True, "job successfully deleted", 201

    def get_job_name(self, job_name, namespace):
        label_selector = f"job-name={job_name}"
        start = time()
        timeout_seconds = 20
        while time() - start < timeout_seconds:
            try:
                pods = self.v1.list_namespaced_pod(
                    namespace,
                    label_selector=label_selector,
                    _request_timeout=MONITOR_REQUEST_TIMEOUT,
                )
                pod_names = [pod.metadata.name for pod in pods.items]
                for name in pod_names:
                    if re.search(job_name, name):
                        return name

            except client.ApiException as e:
                raise e

            sleep(1)

        return None
