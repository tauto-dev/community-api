"""Saved launches a play's survey change breaks, and answering them there.

Workflow play steps and play schedules keep a launch (RunOverrides) with its
survey answers, so an unattended run needs nobody to answer. Editing the play's
survey can leave such a launch unable to start (a new required question, a
changed one). The play form asks for those answers, and saving the play refuses
to leave one broken. Answers to a removed question are not a
problem: a replayed launch drops them (``load_overrides`` with the survey).
"""

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy.orm import Session

from tenant.models.Schedule import Schedule
from tenant.models.Workflow import Workflow
from tenant.services.run_overrides import RunOverrides
from tenant.services.survey import (
    SurveyError,
    keep_masked,
    load_overrides,
    mask_answers,
    stored_overrides,
    survey_vars,
)


@dataclass
class _Launch:
    kind: Literal["workflow", "schedule"]
    name: str
    step: str  # the workflow node key; "" for a schedule
    step_label: str
    stored: str  # RunOverrides JSON as stored, secrets sealed
    store: Callable[[str], None]


def _launches(db: Session, play_id: int) -> Iterator[_Launch]:
    for schedule in db.query(Schedule).filter(Schedule.play_id == play_id):

        def store_schedule(raw: str, schedule: Schedule = schedule) -> None:
            schedule.overrides = raw

        yield _Launch("schedule", schedule.name, "", "", schedule.overrides or "", store_schedule)

    # ponytail: scans every workflow graph (JSON); index steps by play_id if
    # workflows reach the thousands.
    for workflow in db.query(Workflow).order_by(Workflow.name):
        for node in (workflow.graph or {}).get("nodes", []):
            if node.get("kind") != "play" or node.get("play_id") != play_id:
                continue

            def store_node(raw: str, workflow: Workflow = workflow, key: str = node["key"]) -> None:
                # A new dict: SQLAlchemy only sees a reassigned JSON column.
                graph = json.loads(json.dumps(workflow.graph))
                for n in graph["nodes"]:
                    if n.get("key") == key:
                        n["overrides"] = json.loads(raw)
                workflow.graph = graph

            stored = json.dumps(node["overrides"]) if node.get("overrides") else ""
            yield _Launch(
                "workflow", workflow.name, node["key"], node.get("label") or "", stored, store_node
            )


def launch_problem(survey, stored: str, cipher) -> str | None:
    """Why a saved launch can't start with *survey*, or None when it can."""
    try:
        launch = load_overrides(stored, cipher, survey=survey)
        survey_vars(survey, launch.survey_answers if launch else None)
    except ValueError as e:  # SurveyError, or a stored launch that no longer validates
        return str(e)
    return None


def affected_launches(db: Session, play_id: int, survey, cipher) -> list[dict[str, Any]]:
    """The play's saved launches that *survey* breaks, with their answers masked."""
    broken = []
    for launch in _launches(db, play_id):
        problem = launch_problem(survey, launch.stored, cipher)
        if problem is None:
            continue
        answers = json.loads(launch.stored).get("survey_answers") if launch.stored else None
        broken.append(
            {
                "kind": launch.kind,
                "name": launch.name,
                "step": launch.step,
                "step_label": launch.step_label,
                "problem": problem,
                "answers": mask_answers(answers) or {},
            }
        )
    return broken


def answer_launches(db: Session, play_id: int, survey, cipher, entries: list[dict]) -> None:
    """Store each entry's ``survey_answers`` in the matching saved launch.

    A masked secret sent back unchanged keeps the stored one. Nothing is checked
    here: the caller checks every launch afterwards (``affected_launches``).
    Raises SurveyError for an entry that matches no launch of the play.
    """
    launches: dict[tuple[Any, ...], _Launch] = {
        (lch.kind, lch.name, lch.step): lch for lch in _launches(db, play_id)
    }
    for entry in entries:
        key = (entry.get("kind"), entry.get("name"), entry.get("step") or "")
        launch = launches.get(key)
        if launch is None:
            raise SurveyError(f"{key[0]} {key[1]}: it doesn't run this play")
        old = load_overrides(launch.stored, cipher, survey=survey) or RunOverrides()
        answers = keep_masked(entry.get("survey_answers") or {}, old.survey_answers)
        launch.store(
            stored_overrides(old.model_copy(update={"survey_answers": answers}), survey, cipher)
        )


def hide_workflows(launches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*launches* for a caller who may not read workflows: a broken workflow
    step still counts, but its name, step and answers are not shown."""
    return [
        {**launch, "name": "A workflow", "step": "", "step_label": "", "answers": {}}
        if launch["kind"] == "workflow"
        else launch
        for launch in launches
    ]
