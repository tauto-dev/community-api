"""
Play actions: start a run of a play, or cancel one of its runs.
"""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status

from shared.cache.rate_limit_deps import by_namespace, create_abuse_limit
from shared.database.session import get_db_session
from shared.observability.logging import get_logger
from tenant.models.Play import Play
from tenant.models.Run import Run
from tenant.schemas.runs import RunActionResponse
from tenant.services import audit
from tenant.services.job_naming import generate_job_name
from tenant.services.playbook_runner import PlaybookRunner
from tenant.services.run_events import record_run_event
from tenant.services.run_overrides import RunOverrides
from tenant.utils.auth_context import NamespaceAuth

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/plays", tags=["plays"])

# Runs and reruns share it. Per namespace: they arrive through the front server.
run_launch_limit = create_abuse_limit("run_launch", limit=60, key=by_namespace)


@router.post(
    "/{name}/run", response_model=RunActionResponse, dependencies=[Depends(run_launch_limit)]
)
def run_play(
    request: Request,
    name: str,
    ctx: NamespaceAuth,
    overrides: Annotated[RunOverrides | None, Body()] = None,
):
    """Run a play, optionally with launch-time overrides (JSON body)."""
    from tenant.services.billing_gate import ensure_runs_allowed

    ensure_runs_allowed(ctx.namespace)

    for db in get_db_session(ctx.namespace):
        play = db.query(Play).filter_by(name=name).first()
        if not play:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Play not found")

        if not play.project:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Associated project not found"
            )

        job_name = generate_job_name(play.name)
        fernet_key = request.app.state.fernet_secret_key
        runner = PlaybookRunner()
        launch = (
            overrides if overrides and (overrides.changes() or overrides.survey_answers) else None
        )
        result = runner.run(
            play, fernet_key, job_name, ctx.namespace, ctx.user.name or "", launch=launch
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


@router.post("/{name}/cancel/{job_name}", response_model=RunActionResponse)
def cancel_play(
    name: str,
    job_name: str,
    ctx: NamespaceAuth,
):
    """Cancel a running play."""
    for db in get_db_session(ctx.namespace):
        play = db.query(Play).filter_by(name=name).first()
        if not play:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Play not found")

        run = db.query(Run).filter_by(name=job_name).first()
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
        result = runner.cancel(job_name, ctx.namespace)

        if not result.success and result.status_code >= 400:
            raise HTTPException(status_code=result.status_code, detail=result.message)

        record_run_event(ctx.namespace, "cancelled")
        audit.record(db, "cancel", "runs", run.name)
        db.commit()
        return {
            "message": result.message,
            "data": {
                "run_name": run.name,
                "status": result.status or "cancelled",
            },
        }
