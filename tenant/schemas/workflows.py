"""Workflow and workflow run request/response schemas."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from shared.web.schemas import ResponseModel
from tenant.services.workflow_graph import WorkflowGraphIn


class WorkflowIn(BaseModel):
    """Create or update a workflow (JSON body); the graph replaces the saved one."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    description: str = Field("", max_length=1024)
    graph: WorkflowGraphIn = Field(default_factory=WorkflowGraphIn)


class WorkflowOut(ResponseModel):
    id: int | None = None
    name: str
    description: str = ""
    # Nodes carry play names and masked secret answers (workflow_graph.graph_out).
    graph: dict[str, Any]
    createdBy: str = ""
    createdAt: datetime | None = None
    updatedBy: str = ""
    updatedAt: datetime | None = None
    # The workflow's runs, for the list's status columns.
    last_run_name: str | None = None
    last_run_status: str | None = None
    last_run_at: datetime | None = None
    active_runs: int = 0
    awaiting_approval: int = 0
    total_runs: int = 0


class WaitingStep(ResponseModel):
    node_key: str
    label: str


class WorkflowNodeRunOut(ResponseModel):
    node_key: str
    status: str
    run_name: str = ""
    message: str = ""
    decided_by: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None
    # False once the play run it started was deleted (the run page says so, no dead link).
    run_exists: bool = True


class WorkflowRunOut(ResponseModel):
    name: str
    workflow: str
    status: str
    graph: dict[str, Any]
    launchedBy: str = ""
    message: str = ""
    createdAt: datetime | None = None
    finished_at: datetime | None = None
    nodes: list[WorkflowNodeRunOut] = []
    steps_done: int = 0
    steps_total: int = 0
    # Approval steps waiting for a decision.
    waiting: list[WaitingStep] = []


class ApprovalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: str = Field(..., pattern="^(approve|deny)$")


class WorkflowLaunched(ResponseModel):
    message: str
    run_name: str
    status: str
