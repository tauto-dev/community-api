"""
Run action routes for tenant API: stop a running run, or re-run a finished one.
"""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict

from shared.crypto.fernet import cipher_for_session
from shared.observability.logging import get_logger
from tenant.models.Run import Run
from tenant.routes.v1.play_actions import run_launch_limit
from tenant.schemas.runs import RunActionResponse
from tenant.services import audit
from tenant.services.job_naming import generate_job_name
from tenant.services.playbook_runner import PlaybookRunner
from tenant.services.run_events import record_run_event
from tenant.services.run_overrides import RunOverrides
from tenant.services.survey import SurveyError, load_overrides
from tenant.utils.auth_context import NamespaceAuth, TenantDB

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/runs", tags=["runs"])


class RerunRequest(BaseModel):
    """What a rerun may change over the original launch."""

    model_config = ConfigDict(extra="forbid")

    # Hosts to rerun on, e.g. the ones that failed; replaces the original limit.
    limit: str | None = None


@router.post("/{name}/stop", response_model=RunActionResponse)
def stop_run(
    name: str,
    ctx: NamespaceAuth,
    db: TenantDB,
):
    """Stop a running run."""
    run: Run = db.query(Run).filter_by(name=name).first()  # type: ignore[assignment]
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")

    if run.status not in ["running", "pending"]:
        return {
            "message": f"Run already reached terminal state ({run.status})",
            "data": {
                "run_name": run.name,
                "status": run.status,
                "already_terminal": True,
            },
        }

    runner = PlaybookRunner()
    result = runner.cancel(name, ctx.namespace)

    if not result.success and result.status_code >= 400:
        raise HTTPException(status_code=result.status_code, detail=result.message)

    record_run_event(ctx.namespace, "stopped")
    audit.record(db, "stop", "runs", run.name)
    db.commit()
    return {
        "message": result.message,
        "data": {
            "run_name": run.name,
            "status": result.status or "cancelled",
        },
    }


@router.post(
    "/{name}/rerun", response_model=RunActionResponse, dependencies=[Depends(run_launch_limit)]
)
def rerun_run(
    request: Request,
    name: str,
    ctx: NamespaceAuth,
    db: TenantDB,
    body: Annotated[RerunRequest | None, Body()] = None,
):
    """Re-run a past run against the resources it originally used.

    Distinct from ``POST /plays/{name}/run``, which always launches with the
    play's *current* resources. Here the play, project, inventory and hosts are
    replayed from the original run's provenance snapshots, so editing an
    inventory after the fact does not silently change what a rerun does.
    Credentials and the connected network keep their original identity but are
    read at their current value — see ``tenant/services/rerun_resolver``.
    """
    from tenant.services.billing_gate import ensure_runs_allowed
    from tenant.services.rerun_resolver import resolve_rerun

    ensure_runs_allowed(ctx.namespace)

    run: Run = db.query(Run).filter_by(name=name).first()  # type: ignore[assignment]
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")

    play = run.play
    if not play:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="The play this run came from has been deleted",
        )

    # Raises 409 with an actionable message when the run has no provenance
    # or a pinned credential/network has since been deleted.
    resolution = resolve_rerun(db, run)

    # Replay the original launch's overrides too, not just its resources.
    try:
        launch = load_overrides(run.launch_overrides, cipher_for_session(db), survey=play.survey)
    except SurveyError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    if body and body.limit:
        launch = (launch or RunOverrides.model_validate({})).model_copy(
            update={"limit": body.limit}
        )

    job_name = generate_job_name(play.name)
    fernet_key = request.app.state.fernet_secret_key
    runner = PlaybookRunner()
    result = runner.run(
        play,
        fernet_key,
        job_name,
        ctx.namespace,
        ctx.user.name or "",
        exec_overrides=resolution,
        launch=launch,
    )

    if not result.success and result.status_code >= 400:
        raise HTTPException(status_code=result.status_code, detail=result.message)

    record_run_event(ctx.namespace, "started")
    return {
        "message": result.message,
        "data": {
            "run_name": result.run_name or job_name,
            "status": result.status or "running",
        },
    }
