"""Run response schemas.

``vpn_cleanup_token`` is deliberately absent: it identifies an ephemeral VPN
credential and must never reach a client.
"""

import json
from typing import Any, Literal

from pydantic import field_validator

from shared.web.schemas import ResponseModel
from tenant.services.run_termination import TerminationReason


class RunSummary(ResponseModel):
    """Run row as returned by list endpoints."""

    id: int
    name: str
    play: str | None = None
    status: str = ""
    runnedAt: str
    runnedBy: str = ""
    started_at: str | None = None
    finished_at: str | None = None
    duration_seconds: float | None = None
    queue_duration_seconds: float | None = None
    execution_target: str | None = None
    runner_name: str | None = None


class RelatedResource(ResponseModel):
    """Snapshot of a resource as it was when the run started (provenance)."""

    resource_type: str
    resource_name: str
    resource_id: int | None = None
    revision: int | None = None
    exists: bool
    deleted_message: str | None = None
    snapshot: dict[str, Any]
    captured_at: str | None = None


class RunHostResultOut(ResponseModel):
    """One host's PLAY RECAP for the run."""

    host: str
    ok: int = 0
    changed: int = 0
    failed: int = 0
    unreachable: int = 0
    skipped: int = 0
    rescued: int = 0
    ignored: int = 0
    # Tasks that changed the host (would change it, in check mode); [] on older runners
    changed_tasks: list[str] = []


class HostDriftOut(ResponseModel):
    """One host in a check run's drift report (tenant/services/drift.py)."""

    host: str
    state: Literal["new", "ongoing", "resolved", "failed", "clean"]
    changed: int
    baseline_changed: int | None = None
    tasks: list[str] = []
    tasks_added: list[str] = []
    tasks_gone: list[str] = []


class DriftOut(ResponseModel):
    """A check run compared with the previous check run of its play."""

    # None on the play's first check run
    baseline_run: str | None = None
    drifted: int
    new: int
    resolved: int
    hosts: list[HostDriftOut] = []


class RunOut(RunSummary):
    """Run as returned by the detail endpoint."""

    playbook_duration_seconds: float | None = None
    playbook_started: bool | None = None
    playbook_started_at: str | None = None
    termination_reason: TerminationReason | None = None
    stackTrace: str = ""
    logs_truncated: bool
    related_resources: list[RelatedResource] = []
    # What this launch changed from the play's saved settings (RunOverrides)
    launch_overrides: dict[str, Any] | None = None
    # Commit the runner cloned ("" until the playbook finished, or older runners)
    scm_revision: str = ""
    host_results: list[RunHostResultOut] = []
    check_mode: bool = False
    # Set for check runs only
    drift: DriftOut | None = None
    # The play's current launch locks, so the run page hides what a rerun may not change
    play_locked_launch_options: list[str] = []

    @field_validator("launch_overrides", mode="before")
    @classmethod
    def _decode(cls, value: Any) -> Any:
        from tenant.services.survey import masked_overrides

        if isinstance(value, str):
            value = json.loads(value) if value else None
        return masked_overrides(value)


class RunLogsOut(ResponseModel):
    """Log tail for a run, from the live Redis buffer or the database."""

    logs: str
    truncated: bool
    status: str
    source: str
    log_source: str
    termination_reason: TerminationReason | None = None


class RunActionData(ResponseModel):
    run_name: str
    status: str
    already_terminal: bool = False


class RunActionResponse(ResponseModel):
    """Result of starting, stopping or re-running a run."""

    message: str
    data: RunActionData
