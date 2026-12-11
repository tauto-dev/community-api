from types import SimpleNamespace as NS

import pytest

pytestmark = pytest.mark.unit


def test_running_pod_is_retained_and_stopped_before_archive_can_be_deleted():
    from tenant.services.run_log_retention import (
        LOG_FINALIZER,
        release_log_retention,
        stop_for_log_capture,
    )

    calls = []
    pod = NS(
        metadata=NS(name="pod", finalizers=["other/finalizer"], resource_version="1"),
        status=NS(phase="Running", container_statuses=[], init_container_statuses=[]),
    )

    def patch_pod(name, namespace, body, **kwargs):
        assert body[0] == {"op": "test", "path": "/metadata/resourceVersion", "value": "1"}
        calls.append("retain" if LOG_FINALIZER in body[1]["value"] else "release")
        pod.metadata.finalizers = body[1]["value"]

    def suspend(*args, **kwargs):
        calls.append("stop")
        pod.status.phase = "Failed"

    kube = NS(
        v1=NS(
            list_namespaced_pod=lambda *args, **kwargs: NS(items=[pod]),
            read_namespaced_pod=lambda *args, **kwargs: pod,
            patch_namespaced_pod=patch_pod,
        ),
        batchv1_api=NS(patch_namespaced_job=suspend),
    )
    pods = stop_for_log_capture(kube, "job", "tenant")
    assert pods == ["pod"]
    assert calls == ["retain", "stop"]
    assert LOG_FINALIZER in pod.metadata.finalizers
    calls.append("archive committed")
    release_log_retention(kube, "tenant", pods)
    assert calls == ["retain", "stop", "archive committed", "release"]
    assert pod.metadata.finalizers == ["other/finalizer"]


def test_already_finished_pod_needs_no_stop():
    from tenant.services.run_log_retention import stop_for_log_capture

    pod = NS(metadata=NS(name="pod"), status=NS(phase="Succeeded"))
    kube = NS(v1=NS(list_namespaced_pod=lambda *args, **kwargs: NS(items=[pod])))
    assert stop_for_log_capture(kube, "job", "tenant") == ["pod"]


def test_pod_deleted_while_waiting_for_it_to_stop_counts_as_stopped():
    """A concurrent cleanup may delete the pod mid-wait; that must not turn a
    good capture into "Output incomplete"."""
    from kubernetes.client import ApiException

    from tenant.services.run_log_retention import stop_for_log_capture

    pod = NS(
        metadata=NS(name="pod", finalizers=[], resource_version="1"),
        status=NS(phase="Running"),
    )

    def gone(*args, **kwargs):
        raise ApiException(status=404)

    kube = NS(
        v1=NS(
            list_namespaced_pod=lambda *a, **k: NS(items=[pod]),
            read_namespaced_pod=gone,
            patch_namespaced_pod=lambda *a, **k: None,
        ),
        batchv1_api=NS(patch_namespaced_job=lambda *a, **k: None),
    )
    assert stop_for_log_capture(kube, "job", "tenant") == ["pod"]
