"""Shared types for ``KubernetesManager`` and its mixins."""

from collections.abc import Callable
from dataclasses import dataclass, field

from kubernetes import client

# from kubernetes import watch


class KubernetesConnectionError(Exception):
    """Exception raised when there are issues connecting to the Kubernetes cluster."""

    pass


CLUSTER_LOG_BANNER = "Container did not start — showing cluster events"

# (connect, read) seconds for the calls the run monitor makes every poll.
# Without it a hung API server parks a RUN_MONITOR_EXECUTOR worker forever —
# the thread never reaches its own deadline check, and enough of them starve
# the pool so nothing gets monitored or adopted at all.
MONITOR_REQUEST_TIMEOUT = (5, 30)


TERMINAL_WAITING_REASONS = {
    "ErrImagePull",
    "ImagePullBackOff",
    "InvalidImageName",
    "CrashLoopBackOff",
    "CreateContainerConfigError",
    "CreateContainerError",
    "RunContainerError",
    "FailedMount",
    "FailedScheduling",
    "FailedCreatePodSandBox",
    "ErrImageNeverPull",
}

TERMINAL_TERMINATED_REASONS = {
    "OOMKilled",
    "Error",
    "ContainerCannotRun",
    "StartError",
    "DeadlineExceeded",
}


@dataclass
class JobObservation:
    phase: str
    logs: str
    status_code: int
    terminal: bool = False
    log_source: str = "container"
    cluster_failure: bool = False
    reason: str | None = None
    pod_name: str | None = None
    # Formatted "[<iso>] <Type> <Reason>: <message>" lines for every cluster
    # event seen for this job/pod — populated on ALL observations (success
    # included) so callers can persist events even for healthy runs.
    event_lines: list[str] = field(default_factory=list)


class K8sBase:
    """API handles every Kubernetes mixin uses; set by ``KubernetesManager.__init__``."""

    v1: client.CoreV1Api
    batchv1_api: client.BatchV1Api
    event_sink: Callable[[str], None] | None
