import pytest

from tenant.services.run_termination import (
    NOTICE_PREFIX,
    TERMINATION_COPY,
    TerminationReason,
    build_termination_notice,
    build_timeout_notice,
    reason_from_k8s,
)
from tenant.services.run_timeout import get_run_queue_timeout_seconds

pytestmark = pytest.mark.unit


def test_every_reason_has_human_copy():
    """A code with no title would render as the generic fallback in the log."""
    assert set(TERMINATION_COPY) == set(TerminationReason)


def test_every_notice_shares_one_prefix():
    """The log viewer highlights notices with a single rule, so all of them
    must be recognisable from the same marker."""
    for reason in TerminationReason:
        assert build_termination_notice(reason, "detail").startswith(NOTICE_PREFIX)


def test_notice_carries_the_detail():
    notice = build_termination_notice(
        TerminationReason.USER_CANCELLED, "Run cancelled from the dashboard."
    )
    assert notice == "[Tauto · Stopped by user] Run cancelled from the dashboard."


def test_notice_without_detail_has_no_trailing_space():
    assert build_termination_notice(TerminationReason.JOB_VANISHED) == "[Tauto · Job vanished]"


def test_timeout_notice_keeps_the_env_var_name():
    """The frontend's pre-column fallback substring-matches this literal, so a
    run from before termination_reason still surfaces a timeout card."""
    notice = build_timeout_notice(TerminationReason.EXECUTION_TIMEOUT, 1800)
    assert "JOB_MAX_EXECUTION_TIME" in notice
    assert "1800s" in notice


def test_queue_timeout_notice_names_its_own_knob():
    notice = build_timeout_notice(TerminationReason.QUEUE_TIMEOUT, 600)
    assert "RUN_MAX_QUEUE_TIME" in notice
    assert "600s" in notice


@pytest.mark.parametrize(
    ("k8s_reason", "expected"),
    [
        ("ImagePullBackOff", TerminationReason.IMAGE_PULL_FAILED),
        ("ErrImagePull", TerminationReason.IMAGE_PULL_FAILED),
        ("FailedScheduling", TerminationReason.SCHEDULING_FAILED),
        ("OOMKilled", TerminationReason.OOM_KILLED),
        ("Evicted", TerminationReason.EVICTED),
        ("DeadlineExceeded", TerminationReason.EXECUTION_TIMEOUT),
        ("JobNotFound", TerminationReason.JOB_VANISHED),
        ("CrashLoopBackOff", TerminationReason.CONTAINER_ERROR),
    ],
)
def test_kubernetes_reasons_map_to_codes(k8s_reason, expected):
    assert reason_from_k8s(k8s_reason) is expected


@pytest.mark.parametrize("k8s_reason", [None, "", "Error", "Terminated", "Completed"])
def test_non_diagnostic_reasons_map_to_nothing(k8s_reason):
    """A bare non-zero exit is the playbook failing, not an infrastructure
    cause — claiming one would mislabel an ordinary failed run."""
    assert reason_from_k8s(k8s_reason) is None


def test_queue_timeout_never_exceeds_the_execution_timeout(monkeypatch):
    """A queue cap longer than the run cap would extend a run past
    JOB_MAX_EXECUTION_TIME, which is the one bound that must always hold."""
    monkeypatch.setenv("JOB_MAX_EXECUTION_TIME", "300")
    monkeypatch.setenv("RUN_MAX_QUEUE_TIME", "9000")
    assert get_run_queue_timeout_seconds() == 300


def test_queue_timeout_defaults_below_the_execution_timeout(monkeypatch):
    monkeypatch.delenv("RUN_MAX_QUEUE_TIME", raising=False)
    monkeypatch.setenv("JOB_MAX_EXECUTION_TIME", "3600")
    assert get_run_queue_timeout_seconds() == 600
