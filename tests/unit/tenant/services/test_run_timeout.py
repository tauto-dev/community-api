import pytest

from tenant.services.run_timeout import (
    JOB_TIMEOUT_ENV_VAR,
    append_log_notice,
    build_run_timeout_notice,
    get_job_timeout_seconds,
    is_timeout_reason,
)

pytestmark = pytest.mark.unit


def test_get_job_timeout_seconds_uses_default_and_env_override(monkeypatch):
    monkeypatch.delenv(JOB_TIMEOUT_ENV_VAR, raising=False)
    assert get_job_timeout_seconds() == 3600

    monkeypatch.setenv(JOB_TIMEOUT_ENV_VAR, "120")
    assert get_job_timeout_seconds() == 120


def test_build_timeout_notice():
    assert (
        build_run_timeout_notice(90)
        == "Run terminated after reaching JOB_MAX_EXECUTION_TIME (90s)."
    )


def test_is_timeout_reason_detects_supported_variants():
    assert is_timeout_reason("DeadlineExceeded") is True
    assert is_timeout_reason(" exceeded max execution time while running ") is True
    assert is_timeout_reason("Reached job_max_execution_time limit") is True
    assert is_timeout_reason("OOMKilled") is False


def test_append_log_notice_appends_once_and_handles_empty_inputs():
    notice = "[timeout]"

    assert append_log_notice(None, notice) == notice
    assert append_log_notice("line 1", notice) == "line 1\n[timeout]"
    assert append_log_notice("line 1\n[timeout]", notice) == "line 1\n[timeout]"
    assert append_log_notice("line 1", "") == "line 1"
