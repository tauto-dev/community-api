"""Stop observed running pods without deleting their final log source."""

import time

from kubernetes.client import ApiException

from tenant.models.KubernetesManager import MONITOR_REQUEST_TIMEOUT

LOG_FINALIZER = "tauto.io/log-archive"
STOP_WAIT_SECONDS = 60


def _stopped(pod):
    return (pod.status.phase or "").lower() in {"succeeded", "failed"}


def _set_finalizers(kube, namespace, pod, finalizers):
    # JSON Patch replaces the list; strategic-merge would merge a removed
    # finalizer straight back in. resourceVersion prevents lost peer changes.
    kube.v1.patch_namespaced_pod(
        pod.metadata.name,
        namespace,
        [
            {
                "op": "test",
                "path": "/metadata/resourceVersion",
                "value": pod.metadata.resource_version,
            },
            {"op": "add", "path": "/metadata/finalizers", "value": finalizers},
        ],
        _request_timeout=MONITOR_REQUEST_TIMEOUT,
    )


def stop_for_log_capture(kube, job_name, namespace):
    pods = kube.v1.list_namespaced_pod(
        namespace,
        label_selector=f"job-name={job_name}",
        limit=32,
        _request_timeout=MONITOR_REQUEST_TIMEOUT,
    )
    continuation = getattr(getattr(pods, "metadata", None), "_continue", None)
    if isinstance(continuation, str) and continuation:
        raise RuntimeError("Unexpected number of pods for one run; cleanup requires inspection")
    active = [pod for pod in pods.items if not _stopped(pod)]
    for pod in active:
        finalizers = list(pod.metadata.finalizers or [])
        if LOG_FINALIZER not in finalizers:
            _set_finalizers(kube, namespace, pod, finalizers + [LOG_FINALIZER])
    if active:
        kube.batchv1_api.patch_namespaced_job(
            job_name,
            namespace,
            {"spec": {"suspend": True}},
            _request_timeout=MONITOR_REQUEST_TIMEOUT,
        )
        deadline = time.monotonic() + STOP_WAIT_SECONDS
        for pod in active:
            while True:
                try:
                    current = kube.v1.read_namespaced_pod(
                        pod.metadata.name,
                        namespace,
                        _request_timeout=MONITOR_REQUEST_TIMEOUT,
                    )
                except ApiException as exc:
                    if exc.status == 404:
                        break  # already deleted (a concurrent cleanup): stopped
                    raise
                if _stopped(current):
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError("Pod did not stop; retaining its logs for capture retry")
                time.sleep(0.5)
    return [pod.metadata.name for pod in pods.items]


def _release_pod(kube, namespace, name) -> None:
    # One retry: a concurrent pod update fails the resourceVersion test (409/422),
    # and a finalizer left behind blocks job and namespace deletion forever.
    for attempt in range(2):
        try:
            pod = kube.v1.read_namespaced_pod(
                name, namespace, _request_timeout=MONITOR_REQUEST_TIMEOUT
            )
            finalizers = list(pod.metadata.finalizers or [])
            if LOG_FINALIZER in finalizers:
                _set_finalizers(
                    kube, namespace, pod, [item for item in finalizers if item != LOG_FINALIZER]
                )
            return
        except ApiException as exc:
            if exc.status == 404:
                return
            if exc.status not in (409, 422) or attempt:
                raise


def release_log_retention(kube, namespace, pod_names):
    for name in pod_names:
        _release_pod(kube, namespace, name)


def release_job_log_retention(kube, job_name, namespace):
    """Release every pod of the job — also when capture failed before it could
    report which pods it had retained."""
    pods = kube.v1.list_namespaced_pod(
        namespace, label_selector=f"job-name={job_name}", _request_timeout=MONITOR_REQUEST_TIMEOUT
    )
    release_log_retention(kube, namespace, [pod.metadata.name for pod in pods.items])
