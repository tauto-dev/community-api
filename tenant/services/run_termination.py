"""
Why a run ended.

A run that ends abnormally must say so in one place the UI can read as a field
and one line a human can read in the log. Before this module the cause existed
only as free text inside `Run.stackTrace`, in four different shapes, and the
frontend had to substring-match literals to recognise any of them.

`TerminationReason` is the vocabulary. It is mirrored in the frontend as the
`TerminationReason` union in `front/src/types/entities/index.ts` — the two must
stay in step, so add codes to both or neither.

`build_termination_notice` is the single format every notice uses:

    [Tauto · Stopped by user] Run cancelled from the dashboard.

One prefix means the log viewer needs one rule to highlight all of them, rather
than a growing pile of literals to keep matching.
"""

from __future__ import annotations

from enum import StrEnum

# The marker every notice starts with. The frontend log parser keys its
# highlight rule off this exact prefix.
NOTICE_PREFIX = "[Tauto · "


class TerminationReason(StrEnum):
    """Why a run stopped. Values are persisted, so never rename one in place.

    NULL/absent means the run ended normally, or predates the column.
    """

    USER_CANCELLED = "user_cancelled"
    EXECUTION_TIMEOUT = "execution_timeout"
    QUEUE_TIMEOUT = "queue_timeout"
    JOB_VANISHED = "job_vanished"
    CLUSTER_LOST = "cluster_lost"
    MONITOR_ERROR = "monitor_error"
    PREFLIGHT_FAILED = "preflight_failed"
    CLUSTER_UNREACHABLE = "cluster_unreachable"
    SUBMISSION_FAILED = "submission_failed"
    IMAGE_PULL_FAILED = "image_pull_failed"
    SCHEDULING_FAILED = "scheduling_failed"
    OOM_KILLED = "oom_killed"
    EVICTED = "evicted"
    CONTAINER_ERROR = "container_error"


# Short human title for the log notice. The frontend keeps its own, richer copy
# (title + what to do next); this is what lands in the log line itself.
TERMINATION_COPY: dict[TerminationReason, str] = {
    TerminationReason.USER_CANCELLED: "Stopped by user",
    TerminationReason.EXECUTION_TIMEOUT: "Execution timeout",
    TerminationReason.QUEUE_TIMEOUT: "Queue timeout",
    TerminationReason.JOB_VANISHED: "Job vanished",
    TerminationReason.CLUSTER_LOST: "Cluster connection lost",
    TerminationReason.MONITOR_ERROR: "Monitoring error",
    TerminationReason.PREFLIGHT_FAILED: "Preflight failed",
    TerminationReason.CLUSTER_UNREACHABLE: "Cluster unreachable",
    TerminationReason.SUBMISSION_FAILED: "Submission failed",
    TerminationReason.IMAGE_PULL_FAILED: "Image pull failed",
    TerminationReason.SCHEDULING_FAILED: "Could not be scheduled",
    TerminationReason.OOM_KILLED: "Out of memory",
    TerminationReason.EVICTED: "Evicted from node",
    TerminationReason.CONTAINER_ERROR: "Container error",
}


# Kubernetes reason (JobObservation.reason) → our code. The cluster already
# tells us exactly why it killed a pod; before this map that answer was
# formatted into a log line and otherwise thrown away.
_K8S_REASON_MAP: dict[str, TerminationReason] = {
    # Image problems
    "ErrImagePull": TerminationReason.IMAGE_PULL_FAILED,
    "ImagePullBackOff": TerminationReason.IMAGE_PULL_FAILED,
    "InvalidImageName": TerminationReason.IMAGE_PULL_FAILED,
    "ErrImageNeverPull": TerminationReason.IMAGE_PULL_FAILED,
    # Placement
    "FailedScheduling": TerminationReason.SCHEDULING_FAILED,
    "Evicted": TerminationReason.EVICTED,
    # Resource limits
    "OOMKilled": TerminationReason.OOM_KILLED,
    # The cluster enforcing activeDeadlineSeconds, i.e. our own timeout
    "DeadlineExceeded": TerminationReason.EXECUTION_TIMEOUT,
    # The Job object is gone
    "JobNotFound": TerminationReason.JOB_VANISHED,
    # Everything else terminal is the container failing to start or run
    "CrashLoopBackOff": TerminationReason.CONTAINER_ERROR,
    "CreateContainerConfigError": TerminationReason.CONTAINER_ERROR,
    "CreateContainerError": TerminationReason.CONTAINER_ERROR,
    "RunContainerError": TerminationReason.CONTAINER_ERROR,
    "FailedMount": TerminationReason.CONTAINER_ERROR,
    "FailedCreatePodSandBox": TerminationReason.CONTAINER_ERROR,
    "ContainerCannotRun": TerminationReason.CONTAINER_ERROR,
    "StartError": TerminationReason.CONTAINER_ERROR,
    "BackoffLimitExceeded": TerminationReason.CONTAINER_ERROR,
}


# Detail text for the two deadline notices. The literal env-var names stay in
# the message on purpose: the frontend's legacy substring check keys off
# "JOB_MAX_EXECUTION_TIME" for runs that predate the termination_reason column.
_TIMEOUT_DETAIL: dict[TerminationReason, str] = {
    TerminationReason.EXECUTION_TIMEOUT: (
        "Run terminated after reaching JOB_MAX_EXECUTION_TIME ({seconds}s)."
    ),
    TerminationReason.QUEUE_TIMEOUT: (
        "Run never started executing within RUN_MAX_QUEUE_TIME ({seconds}s)."
    ),
}


INCOMPLETE_OUTPUT_NOTICE = (
    f"{NOTICE_PREFIX}Output incomplete] Final output could not be captured; "
    "the last lines of this run may be missing."
)


def build_outcome_notice(status: str) -> str:
    """Last line of a run that ended on its own (abnormal endings carry a
    termination notice instead), so the output never just stops mid-air."""
    if status == "succeeded":
        return f"{NOTICE_PREFIX}Run succeeded]"
    # Not "Ansible failed": the runner can exit before Ansible starts (git
    # clone, VPN handshake) — the output above says which step it was.
    return f"{NOTICE_PREFIX}Run failed] The run exited with an error — see the output above."


def build_termination_notice(reason: TerminationReason, detail: str | None = None) -> str:
    """Return the canonical one-line notice for *reason*."""
    title = TERMINATION_COPY.get(reason, "Run terminated")
    clean_detail = (detail or "").strip()
    line = f"{NOTICE_PREFIX}{title}]"
    return f"{line} {clean_detail}" if clean_detail else line


def reason_from_k8s(k8s_reason: str | None) -> TerminationReason | None:
    """Map a Kubernetes reason string onto a termination code.

    Returns None for reasons that are not a diagnosis — a plain ``Error`` or
    ``Terminated`` only says the container exited non-zero, which is the
    playbook's own failure, not an infrastructure cause worth surfacing.
    """
    if not k8s_reason:
        return None
    return _K8S_REASON_MAP.get(k8s_reason.strip())


def build_timeout_notice(reason: TerminationReason, seconds: int) -> str:
    """Return the canonical notice for a deadline that was exceeded."""
    return build_termination_notice(reason, _TIMEOUT_DETAIL[reason].format(seconds=seconds))
