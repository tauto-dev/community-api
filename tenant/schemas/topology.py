"""Workspace topology (canvas graph) response schemas."""

from typing import Any, Literal

from pydantic import Field

from shared.web.schemas import ResponseModel
from tenant.models.ConnectedNetwork import ConnectedNetworkType


class TopologyHost(ResponseModel):
    id: int
    name: str
    hostname: str = ""
    ip: str = ""


class TopologyInventory(ResponseModel):
    id: int
    name: str
    description: str = ""
    hosts: list[str]


class TopologyPlay(ResponseModel):
    id: int
    name: str
    description: str = ""
    inventory: str | None = None
    connected_network: str | None = None
    connected_network_type: ConnectedNetworkType | None = None
    # So the canvas Run asks the survey first (as PlaySummary does for the table).
    survey: list[dict[str, Any]] = Field(default_factory=list)
    locked_launch_options: list[str] = Field(default_factory=list)


class TopologyRun(ResponseModel):
    id: int
    name: str
    play: str | None = None
    status: str = ""
    runnedAt: str
    runnedBy: str = ""
    # The workflow whose run started this play run, if one did.
    workflow: str | None = None


class TopologyWaitingStep(ResponseModel):
    node_key: str
    label: str


class TopologyWorkflow(ResponseModel):
    """A workflow on the canvas, with its active run's progress (if one runs)."""

    id: int
    name: str
    steps: int = 0
    status: Literal["idle", "running", "awaiting_approval"] = "idle"
    # The active run shown (the latest one, when several run at once).
    run: str | None = None
    active_runs: int = 0
    steps_done: int = 0
    steps_total: int = 0
    # Approval steps of that run waiting for a decision.
    waiting: list[TopologyWaitingStep] = []
    plays: list[str] = []


class TopologyEdge(ResponseModel):
    source_type: Literal["host", "inventory", "play"]
    source_id: int
    target_type: Literal["inventory", "play", "run", "workflow"]
    target_id: int
    relation: Literal["member_of", "used_by_play", "executed_as", "step_of"]


class TopologyNodes(ResponseModel):
    hosts: list[TopologyHost]
    inventories: list[TopologyInventory]
    plays: list[TopologyPlay]
    runs: list[TopologyRun]
    # Only for callers who may read workflows.
    workflows: list[TopologyWorkflow] = []


class TopologyOut(ResponseModel):
    nodes: TopologyNodes
    edges: list[TopologyEdge]
    # True when a node type had more than `limit` rows: the graph shows the first ones.
    truncated: bool = False
