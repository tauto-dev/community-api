"""
Plays routes for tenant API — create, update, delete and actions.

Reads (list/detail) live in ``plays.py``; the write logic lives in
``tenant/services/play_service.py``.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status

from shared.crypto.fernet import cipher_for_session
from shared.database.session import get_db_session
from shared.web.schemas import (
    BulkDeleteRequest,
    BulkDeleteResponse,
    MessageResponse,
    NamedMessageResponse,
)
from tenant.models.Play import Play
from tenant.schemas.plays import (
    PlayCreateForm,
    PlayUpdateForm,
    SurveyImpactIn,
    SurveyImpactResponse,
)
from tenant.services import play_service
from tenant.services.survey import SurveyError, parse_survey
from tenant.services.survey_impact import affected_launches, hide_workflows
from tenant.utils.auth_context import NamespaceAuth
from tenant.utils.auth_permissions import can_read_workflows, can_write_workflows

router = APIRouter(prefix="/api/v1/plays", tags=["plays"])


@router.post("", response_model=NamedMessageResponse, status_code=status.HTTP_201_CREATED)
def create_play(ctx: NamespaceAuth, data: Annotated[PlayCreateForm, Form()]):
    """Create a new play."""
    for db in get_db_session(ctx.namespace):
        play_service.create_play(db, name=data.name, form=data, user=ctx.user.name or "")
    return {"message": "Play created", "name": data.name}


async def _runner_submitted(request: Request) -> bool:
    """Whether the form carried a ``runner`` field at all, empty or not.

    FastAPI drops empty form fields before validation, so on the model an
    empty ``runner`` (clear the pin) looks the same as an omitted one (keep it).
    Starlette caches the parsed form, so this doesn't read the body twice.
    """
    return "runner" in await request.form()


@router.post("/{name}", response_model=MessageResponse)
def update_play(
    name: str,
    ctx: NamespaceAuth,
    data: Annotated[PlayUpdateForm, Form()],
    runner_submitted: Annotated[bool, Depends(_runner_submitted)],
):
    """Update an existing play.

    Omitting ``runner`` keeps the current pin; sending it empty clears it.
    """
    for db in get_db_session(ctx.namespace):
        play_service.update_play(
            db,
            name,
            new_name=data.name,
            form=data,
            user=ctx.user.name or "",
            runner_submitted=runner_submitted,
            can_answer_workflows=can_write_workflows(ctx),
            can_see_workflows=can_read_workflows(ctx),
        )
    return {"message": "Play updated successfully"}


@router.post("/{name}/survey-impact", response_model=SurveyImpactResponse)
def survey_impact(name: str, body: SurveyImpactIn, ctx: NamespaceAuth):
    """The play's saved launches (workflow steps, schedules) a draft survey breaks.

    Read-only: the play form asks for their answers before saving, and the save
    refuses to leave one broken.
    """
    for db in get_db_session(ctx.namespace):
        play = db.query(Play).filter_by(name=name).first()
        if play is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Play not found")
        try:
            survey = parse_survey(body.survey)
        except SurveyError as e:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)
            ) from e
        launches = affected_launches(db, play.id, survey, cipher_for_session(db))
        return {"data": launches if can_read_workflows(ctx) else hide_workflows(launches)}
    return {"data": []}


@router.delete(
    "/bulk",
    response_model=BulkDeleteResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete multiple plays by name",
)
def bulk_delete_plays(
    body: BulkDeleteRequest,
    ctx: NamespaceAuth,
) -> BulkDeleteResponse:
    """Delete multiple plays in one request.

    Returns a list of deleted play names and a map of any errors encountered.
    """
    deleted: list[str] = []
    errors: dict[str, str] = {}
    for db in get_db_session(ctx.namespace):
        deleted, errors = play_service.delete_plays(db, body.names)
    return BulkDeleteResponse(deleted=deleted, errors=errors)


@router.delete("/{name}", response_model=MessageResponse)
def delete_play(
    name: str,
    ctx: NamespaceAuth,
):
    """Delete a play."""
    for db in get_db_session(ctx.namespace):
        play_service.delete_play(db, name)
    return {"message": "Play deleted"}
