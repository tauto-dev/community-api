"""Play and workflow schedules: cron validation, next fire time, and writes.

A schedule's target is a play (with optional launch overrides) or a workflow
(no overrides: a workflow's steps carry their own). Used by
``tenant/routes/v1/play_schedules.py``; the sweep that fires them is
``tenant/services/schedule_sweep.py``.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter
from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shared.crypto.fernet import cipher_for_session
from shared.observability.logging import get_logger
from tenant.models.Play import Play
from tenant.models.Schedule import Schedule
from tenant.models.Workflow import Workflow
from tenant.services.run_overrides import RunOverrides, locked_message, locked_overrides
from tenant.services.survey import keep_masked, load_overrides, stored_overrides, survey_vars

logger = get_logger(__name__)


def validate_cron(cron: str, timezone: str) -> None:
    """Raise ValueError with a user-facing message for an unusable schedule."""
    if len(cron.split()) != 5 or not croniter.is_valid(cron):
        raise ValueError(
            f"Invalid cron expression '{cron}': use five fields "
            "(minute hour day-of-month month day-of-week), e.g. '0 3 * * *'"
        )
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(
            f"Unknown timezone '{timezone}': use an IANA name like 'Europe/Paris'"
        ) from e


def next_fire(cron: str, timezone: str, after: datetime) -> datetime:
    """The first fire time strictly after *after*, in UTC (DST-aware in *timezone*)."""
    local = after.astimezone(ZoneInfo(timezone))
    return croniter(cron, local).get_next(datetime).astimezone(UTC)


Target = Play | Workflow


def get_target(db: Session, *, play: str | None = None, workflow: str | None = None) -> Target:
    """The play or the workflow named (exactly one given); 404 if it doesn't exist."""
    target: Target | None = (
        db.query(Play).filter_by(name=play).first()
        if play
        else db.query(Workflow).filter_by(name=workflow).first()
    )
    if not target:
        label = "Play" if play else "Workflow"
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{label} not found")
    return target


def _owned_by(target: Target) -> dict:
    return {"play_id": target.id} if isinstance(target, Play) else {"workflow_id": target.id}


def get_schedule(db: Session, target: Target, name: str) -> Schedule:
    schedule = db.query(Schedule).filter_by(**_owned_by(target), name=name).first()
    if not schedule:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schedule not found")
    return schedule


def list_schedules(db: Session, target: Target) -> list[Schedule]:
    return db.query(Schedule).filter_by(**_owned_by(target)).order_by(Schedule.name).all()


def _apply(
    schedule: Schedule,
    play: Play | None,
    *,
    cron: str,
    timezone: str,
    enabled: bool,
    overrides: RunOverrides | None,
    cipher,
) -> None:
    if overrides is not None and play is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A workflow schedule takes no launch options: set them on its steps",
        )
    try:
        validate_cron(cron, timezone)
        if overrides and overrides.survey_answers:
            # A secret sent back masked keeps the one already stored.
            previous = load_overrides(schedule.overrides or "", cipher)
            answers = keep_masked(
                overrides.survey_answers, previous.survey_answers if previous else None
            )
            overrides = overrides.model_copy(update={"survey_answers": answers})
        # Checked again when the schedule fires: the survey may change meanwhile.
        survey_vars(play.survey if play else None, overrides.survey_answers if overrides else None)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    # Checked again when the schedule fires: the play's locks may change meanwhile.
    locked = locked_overrides(play.locked_launch_options, play, overrides) if play else []
    if locked:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=locked_message(locked)
        )
    schedule.cron = cron
    schedule.timezone = timezone
    schedule.enabled = enabled
    schedule.overrides = (
        stored_overrides(overrides, play.survey if play else None, cipher)
        if overrides and (overrides.changes() or overrides.survey_answers)
        else ""
    )
    # Re-armed from now on every save, so editing never fires a missed tick.
    schedule.next_run_at = next_fire(cron, timezone, datetime.now(UTC)) if enabled else None


def _commit(db: Session, action: str, name: str) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A schedule with that name already exists here",
        ) from exc
    except Exception as exc:
        db.rollback()
        logger.exception("schedule_service.save_failed", action=action, schedule=name)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to {action} schedule"
        ) from exc


def create_schedule(db: Session, target: Target, *, name: str, user: str, **fields) -> Schedule:
    if not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Name is required")
    play = target if isinstance(target, Play) else None
    schedule = Schedule(name=name, createdBy=user)
    _apply(schedule, play, cipher=cipher_for_session(db), **fields)
    if play is not None:
        schedule.play = play
    else:
        schedule.workflow = target  # type: ignore[assignment]
    db.add(schedule)
    _commit(db, "create", name)
    return schedule


def update_schedule(
    db: Session, target: Target, name: str, *, new_name: str | None, user: str, **fields
) -> Schedule:
    schedule = get_schedule(db, target, name)
    if new_name:
        schedule.name = new_name
    _apply(schedule, schedule.play, cipher=cipher_for_session(db), **fields)
    schedule.updatedBy = user
    _commit(db, "update", name)
    return schedule


def delete_schedule(db: Session, target: Target, name: str) -> None:
    db.delete(get_schedule(db, target, name))
    _commit(db, "delete", name)
