"""KubernetesManager.get_job_observation maps Job/pod state to a run observation."""

from types import SimpleNamespace

import pytest
from kubernetes import client

from tenant.models.KubernetesManager import KubernetesManager

pytestmark = pytest.mark.unit


def _manager(job=None, pod=None, logs="", job_error=None):
    manager = KubernetesManager.__new__(KubernetesManager)
    manager.event_sink = None

    def read_job(*_a, **_k):
        if job_error:
            raise job_error
        return job

    manager.batchv1_api = SimpleNamespace(read_namespaced_job=read_job)
    manager.v1 = SimpleNamespace(
        read_namespaced_pod=lambda **_k: pod,
        list_namespaced_pod=lambda *_a, **_k: SimpleNamespace(items=[pod] if pod else []),
    )
    manager._collect_relevant_events = lambda *_a: ([], [])
    manager._safe_read_pod_log = lambda *_a, **_k: logs
    return manager


def _job(*conditions):
    return SimpleNamespace(
        status=SimpleNamespace(
            conditions=[
                SimpleNamespace(type=t, status="True", reason=r, message=None)
                for t, r in conditions
            ]
        )
    )


def _pod(phase="Running", terminated=None, waiting=None):
    state = SimpleNamespace(waiting=waiting, terminated=terminated)
    return SimpleNamespace(
        metadata=SimpleNamespace(name="pod-1"),
        status=SimpleNamespace(
            phase=phase,
            reason=None,
            init_container_statuses=[],
            container_statuses=[SimpleNamespace(state=state)],
        ),
    )


def test_missing_job_is_a_terminal_cluster_failure():
    obs = _manager(job_error=client.ApiException(status=404)).get_job_observation("j", "ns")

    assert (obs.phase, obs.terminal, obs.cluster_failure, obs.status_code) == (
        "failed",
        True,
        True,
        404,
    )


def test_no_pod_yet_is_pending():
    obs = _manager(job=_job()).get_job_observation("j", "ns")

    assert (obs.phase, obs.terminal, obs.log_source, obs.cluster_failure) == (
        "pending",
        False,
        "cluster",
        False,
    )


def test_failed_container_reports_its_own_logs():
    terminated = SimpleNamespace(reason="Error", exit_code=2, message="")
    obs = _manager(job=_job(), pod=_pod("Failed", terminated), logs="boom\n").get_job_observation(
        "j", "ns"
    )

    assert (obs.phase, obs.log_source, obs.cluster_failure, obs.logs) == (
        "failed",
        "container",
        False,
        "boom",
    )


def test_failed_container_without_logs_falls_back_to_cluster_logs():
    terminated = SimpleNamespace(reason="OOMKilled", exit_code=137, message="oom")
    obs = _manager(job=_job(), pod=_pod("Failed", terminated), logs="").get_job_observation(
        "j", "ns"
    )

    assert (obs.log_source, obs.cluster_failure, obs.reason) == ("cluster", True, "OOMKilled")


@pytest.mark.parametrize(
    ("recap", "phase"),
    [("ok=3 changed=1 failed=0 unreachable=0", "succeeded"), ("ok=1 failed=2", "failed")],
)
def test_completed_job_reads_the_ansible_recap(recap, phase):
    obs = _manager(
        job=_job(("Complete", None)), pod=_pod("Succeeded"), logs=recap
    ).get_job_observation("j", "ns")

    assert (obs.phase, obs.terminal, obs.reason) == (phase, True, "Completed")
