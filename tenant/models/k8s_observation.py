"""Observing a runner Job: what phase it is in, and the logs worth showing."""

import re

from kubernetes import client

from tenant.models.k8s_pod_logs import PodLogsMixin
from tenant.models.k8s_types import (
    MONITOR_REQUEST_TIMEOUT,
    TERMINAL_TERMINATED_REASONS,
    TERMINAL_WAITING_REASONS,
    JobObservation,
    KubernetesConnectionError,
)


def _observation(
    phase: str,
    logs: str,
    terminal: bool,
    log_source: str,
    reason: str | None,
    pod_name: str | None,
    event_lines: list[str] | None = None,
) -> JobObservation:
    # A cluster failure is exactly a failed run with nothing but cluster logs.
    return JobObservation(
        phase=phase,
        logs=logs,
        status_code=200,
        terminal=terminal,
        log_source=log_source,
        cluster_failure=phase == "failed" and log_source == "cluster",
        reason=reason,
        pod_name=pod_name,
        event_lines=event_lines or [],
    )


class ObservationMixin(PodLogsMixin):
    def _job_failed_condition(self, job) -> str | None:
        conditions = getattr(getattr(job, "status", None), "conditions", None) or []
        for condition in conditions:
            if condition.type == "Failed" and condition.status == "True":
                return condition.reason or condition.message or "Job failed"
        return None

    def _job_succeeded(self, job) -> bool:
        conditions = getattr(getattr(job, "status", None), "conditions", None) or []
        return any(c.type == "Complete" and c.status == "True" for c in conditions)

    def _find_pod(self, job_name: str, namespace: str, pod_name: str | None):
        """The named pod if it still exists, else the Job's first pod (or None)."""
        if pod_name:
            try:
                return self.v1.read_namespaced_pod(
                    name=pod_name, namespace=namespace, _request_timeout=MONITOR_REQUEST_TIMEOUT
                )
            except client.ApiException:
                pass
        pods = self.v1.list_namespaced_pod(
            namespace,
            label_selector=f"job-name={job_name}",
            _request_timeout=MONITOR_REQUEST_TIMEOUT,
        )
        return pods.items[0] if pods.items else None

    def get_job_observation(
        self, job_name: str, namespace: str, pod_name: str | None = None
    ) -> JobObservation:
        try:
            job = self.batchv1_api.read_namespaced_job(
                job_name, namespace, _request_timeout=MONITOR_REQUEST_TIMEOUT
            )
        except client.ApiException as e:
            if e.status in {503, 504}:
                raise KubernetesConnectionError(
                    f"Connection error while getting job details: {e.reason}"
                ) from e
            return JobObservation(
                phase="failed",
                logs=self._build_cluster_logs("Job not found in cluster", []),
                status_code=e.status,
                terminal=True,
                log_source="cluster",
                cluster_failure=True,
                reason="JobNotFound",
                pod_name=pod_name,
            )

        pod = self._find_pod(job_name, namespace, pod_name)
        pod_name = pod.metadata.name if pod else None

        events, event_notices = self._collect_relevant_events(namespace, job_name, pod_name)
        event_lines = event_notices + (self._format_events(events).splitlines() if events else [])
        failed_reason = self._job_failed_condition(job)

        if not pod:
            if failed_reason:
                return _observation(
                    "failed",
                    self._build_cluster_logs(failed_reason, events),
                    True,
                    "cluster",
                    failed_reason,
                    None,
                    event_lines,
                )
            warning_event = next(
                (
                    event
                    for event in events
                    if getattr(event, "type", "") == "Warning"
                    and getattr(event, "reason", "") in TERMINAL_WAITING_REASONS
                ),
                None,
            )
            if warning_event:
                reason = getattr(warning_event, "reason", "ClusterFailure")
                logs = self._build_cluster_logs(
                    reason, events, getattr(warning_event, "message", None)
                )
                return _observation("failed", logs, True, "cluster", reason, None, event_lines)
            logs = self._build_cluster_logs("Waiting for container to start", events)
            return _observation("pending", logs, False, "cluster", "Pending", None, event_lines)

        phase = (pod.status.phase or "Pending").lower()

        if getattr(pod.status, "reason", None) == "Evicted":
            logs = self._build_cluster_logs("Evicted", events, getattr(pod.status, "message", None))
            return _observation("failed", logs, True, "cluster", "Evicted", pod_name, event_lines)

        container_statuses = (pod.status.init_container_statuses or []) + (
            pod.status.container_statuses or []
        )
        for container_status in container_statuses:
            if container_status.state.waiting:
                reason = container_status.state.waiting.reason or "Waiting"
                message = container_status.state.waiting.message or ""
                if reason in TERMINAL_WAITING_REASONS:
                    logs = self._build_cluster_logs(reason, events, message)
                    return _observation(
                        "failed", logs, True, "cluster", reason, pod_name, event_lines
                    )
                if reason in {"ContainerCreating", "PodInitializing"}:
                    logs = self._build_cluster_logs(
                        reason, events, message or "Waiting for container to start"
                    )
                    return _observation(
                        "pending", logs, False, "cluster", reason, pod_name, event_lines
                    )

            if container_status.state.terminated:
                terminated = container_status.state.terminated
                reason = terminated.reason or "Terminated"
                if terminated.exit_code != 0 or reason in TERMINAL_TERMINATED_REASONS:
                    # The pod may carry a VPN sidecar: always read the MAIN container
                    # (named after the job) or the read fails with 400 on
                    # multi-container pods.
                    logs = (
                        self._safe_read_pod_log(pod_name, namespace, container=job_name).strip()
                        if pod_name
                        else ""
                    )
                    # Events are NOT embedded in container logs — the caller
                    # composes them from event_lines so they accumulate across polls.
                    source = "container" if logs else "cluster"
                    if not logs:
                        logs = self._build_cluster_logs(reason, events, terminated.message or "")
                    return _observation("failed", logs, True, source, reason, pod_name, event_lines)

        container_logs = (
            self._safe_read_pod_log(pod_name, namespace, container=job_name) if pod_name else ""
        )
        if failed_reason:
            source = "container" if container_logs.strip() else "cluster"
            logs = container_logs.strip() or self._build_cluster_logs(failed_reason, events)
            return _observation("failed", logs, True, source, failed_reason, pod_name, event_lines)

        if self._job_succeeded(job) or phase == "succeeded":
            normalized = (
                "failed"
                if re.search(r"failed=(?!0)|unreachable=(?!0)", container_logs or "")
                else "succeeded"
            )
            return _observation(
                normalized, container_logs, True, "container", "Completed", pod_name, event_lines
            )

        return _observation(
            "running" if phase == "running" else "pending",
            container_logs or self._build_cluster_logs("Waiting for job output", events),
            False,
            "container" if container_logs else "cluster",
            phase,
            pod_name,
            event_lines,
        )

    def get_job_logs(self, pod_name, namespace):
        try:
            pod = self.v1.read_namespaced_pod(
                name=pod_name, namespace=namespace, _request_timeout=MONITOR_REQUEST_TIMEOUT
            )

            if pod.status.container_statuses:
                for status in pod.status.container_statuses:
                    if status.state.waiting:
                        reason = status.state.waiting.reason
                        message = status.state.waiting.message
                        if reason in ["ErrImagePull", "ImagePullBackOff", "InvalidImageName"]:
                            return "Failed", f"Image fetch error: {reason} - {message}", 200

            phase = pod.status.phase
            try:
                logs = self._safe_read_pod_log(pod_name, namespace)
            except client.ApiException as log_error:
                logs = f"Could not retrieve logs: {log_error.reason}"
            except Exception as e:
                logs = f"Error retrieving logs: {str(e)}"

            return phase, logs, 200

        except client.ApiException as e:
            if e.status == 503 or e.status == 504:
                raise KubernetesConnectionError(
                    f"Connection error while getting logs: {e.reason}"
                ) from e
            return None, None, e.status
        except Exception as e:
            raise KubernetesConnectionError(f"Unexpected error while getting logs: {str(e)}") from e
