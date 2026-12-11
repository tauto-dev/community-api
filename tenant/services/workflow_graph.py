"""A workflow's graph: what a save accepts, and how it is stored and shown.

The API takes plays by name; the stored graph keeps ``play_id`` (plays can be
renamed) and each play node's launch overrides as stored RunOverrides, with
secret survey answers sealed (tenant/services/survey.py).
"""

import json
from graphlib import CycleError, TopologicalSorter
from typing import Any, Literal

from fastapi import HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from tenant.models.Play import Play
from tenant.services.run_overrides import RunOverrides, locked_message, locked_overrides
from tenant.services.survey import (
    keep_masked,
    load_overrides,
    masked_overrides,
    stored_overrides,
    survey_vars,
)

MAX_NODES = 100
Condition = Literal["success", "failure", "always"]


class WorkflowNodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    kind: Literal["play", "approval"]
    label: str = Field("", max_length=128)
    play: str | None = Field(None, max_length=64, description="Play name (play nodes)")
    overrides: RunOverrides | None = None
    approval_timeout_minutes: int | None = Field(
        None, ge=1, le=10080, description="Approval nodes: deny after this long (none = wait)"
    )
    x: float = 0
    y: float = 0


class WorkflowEdgeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field(max_length=64)
    target: str = Field(max_length=64)
    condition: Condition = "success"


class WorkflowGraphIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nodes: list[WorkflowNodeIn] = Field(default_factory=list, max_length=MAX_NODES)
    edges: list[WorkflowEdgeIn] = Field(default_factory=list, max_length=MAX_NODES * 5)


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail)


def _check_shape(graph: WorkflowGraphIn) -> None:
    keys = [n.key for n in graph.nodes]
    if len(set(keys)) != len(keys):
        raise _invalid("Each workflow node needs its own key")
    known = set(keys)
    seen: set[tuple[str, str]] = set()
    parents: dict[str, set[str]] = {k: set() for k in keys}
    for edge in graph.edges:
        if edge.source not in known or edge.target not in known:
            raise _invalid(f"Link {edge.source} -> {edge.target} names an unknown node")
        if edge.source == edge.target:
            raise _invalid(f"Node {edge.source} can't link to itself")
        if (edge.source, edge.target) in seen:
            raise _invalid(f"Nodes {edge.source} and {edge.target} are linked twice")
        seen.add((edge.source, edge.target))
        parents[edge.target].add(edge.source)
    try:
        tuple(TopologicalSorter(parents).static_order())
    except CycleError as e:
        raise _invalid("A workflow can't loop: " + " -> ".join(e.args[1])) from e


def build_graph(db: Session, graph: WorkflowGraphIn, previous: dict | None, cipher) -> dict:
    """The graph to store, or a 422 saying what is wrong with it."""
    _check_shape(graph)
    old_nodes = {n.get("key"): n for n in (previous or {}).get("nodes", [])}
    nodes = []
    for node in graph.nodes:
        stored: dict[str, Any] = {
            "key": node.key,
            "kind": node.kind,
            "label": node.label,
            "x": node.x,
            "y": node.y,
        }
        if node.kind == "approval":
            if node.play or node.overrides:
                raise _invalid(f"Approval step {node.key} runs no play")
            stored["approval_timeout_minutes"] = node.approval_timeout_minutes
            nodes.append(stored)
            continue
        if not node.play:
            raise _invalid(f"Node {node.key} needs a play")
        play = db.query(Play).filter_by(name=node.play).first()
        if play is None:
            raise _invalid(f"Play '{node.play}' not found")
        overrides = node.overrides
        try:
            if overrides and overrides.survey_answers:
                # A secret sent back masked keeps the one stored on this node.
                old = old_nodes.get(node.key)
                old_launch = (
                    load_overrides(json.dumps(old["overrides"]), cipher)
                    if old and old.get("overrides") and old.get("play_id") == play.id
                    else None
                )
                answers = keep_masked(
                    overrides.survey_answers, old_launch.survey_answers if old_launch else None
                )
                overrides = overrides.model_copy(update={"survey_answers": answers})
            # Checked again at launch: the play's locks and survey may change.
            survey_vars(play.survey, overrides.survey_answers if overrides else None)
        except ValueError as e:
            raise _invalid(f"Node {node.key}: {e}") from e
        locked = locked_overrides(play.locked_launch_options, play, overrides)
        if locked:
            raise _invalid(f"Node {node.key}: {locked_message(locked)}")
        stored["play_id"] = play.id
        stored["overrides"] = (
            json.loads(stored_overrides(overrides, play.survey, cipher)) if overrides else None
        )
        nodes.append(stored)
    edges = [e.model_dump() for e in graph.edges]
    return {"nodes": nodes, "edges": edges}


def graph_out(db: Session, graph: dict | None) -> dict:
    """*graph* as a response shows it: play names, secret answers masked."""
    graph = graph or {}
    ids = {n.get("play_id") for n in graph.get("nodes", []) if n.get("play_id")}
    rows = db.query(Play.id, Play.name).filter(Play.id.in_(ids)).all() if ids else []
    names: dict[int, str] = {play_id: play_name for play_id, play_name in rows}
    nodes = []
    for node in graph.get("nodes", []):
        shown = {k: v for k, v in node.items() if k != "play_id"}
        if node.get("kind") == "play":
            shown["play"] = names.get(node.get("play_id"))  # None: the play was deleted
            shown["overrides"] = masked_overrides(node.get("overrides"))
        nodes.append(shown)
    return {"nodes": nodes, "edges": list(graph.get("edges", []))}
