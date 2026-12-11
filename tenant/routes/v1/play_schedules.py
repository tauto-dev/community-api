"""
Play and workflow schedules: run a play or a workflow on a cron schedule.

Nested under the play (or the workflow) so its permission covers them, as
running it already does. Both routers share the handlers; only the target differs.
"""

from fastapi import APIRouter, status

from shared.database.session import get_db_session
from shared.web.schemas import DataResponse, MessageResponse
from tenant.schemas.schedules import ScheduleIn, ScheduleOut, ScheduleUpdate
from tenant.services import schedule_service
from tenant.utils.auth_context import NamespaceAuth

router = APIRouter(prefix="/api/v1/plays", tags=["schedules"])
workflow_router = APIRouter(prefix="/api/v1/workflows", tags=["schedules"])


def _fields(body: ScheduleIn) -> dict:
    return {
        "cron": body.cron.strip(),
        "timezone": body.timezone.strip() or "UTC",
        "enabled": body.enabled,
        "overrides": body.overrides,
    }


def _add_routes(api: APIRouter, kind: str) -> None:
    """CRUD under ``/{target}/schedules``, where target names a play or a workflow."""

    def target(db, name: str):
        return schedule_service.get_target(db, **{kind: name})

    @api.get(
        "/{target_name}/schedules",
        response_model=DataResponse[list[ScheduleOut]],
        operation_id=f"list_{kind}_schedules",
    )
    def list_schedules(target_name: str, ctx: NamespaceAuth):
        """List the schedules."""
        for db in get_db_session(ctx.namespace):
            rows = schedule_service.list_schedules(db, target(db, target_name))
            return {"data": [ScheduleOut.model_validate(r) for r in rows]}

    @api.post(
        "/{target_name}/schedules",
        response_model=DataResponse[ScheduleOut],
        status_code=status.HTTP_201_CREATED,
        operation_id=f"create_{kind}_schedule",
    )
    def create_schedule(target_name: str, body: ScheduleIn, ctx: NamespaceAuth):
        """Create a schedule."""
        for db in get_db_session(ctx.namespace):
            schedule = schedule_service.create_schedule(
                db,
                target(db, target_name),
                name=body.name.strip(),
                user=ctx.user.name or "",
                **_fields(body),
            )
            return {"data": ScheduleOut.model_validate(schedule)}

    @api.post(
        "/{target_name}/schedules/{name}",
        response_model=DataResponse[ScheduleOut],
        operation_id=f"update_{kind}_schedule",
    )
    def update_schedule(target_name: str, name: str, body: ScheduleUpdate, ctx: NamespaceAuth):
        """Update a schedule; saving re-arms it from now."""
        for db in get_db_session(ctx.namespace):
            schedule = schedule_service.update_schedule(
                db,
                target(db, target_name),
                name,
                new_name=body.name.strip() if body.name else None,
                user=ctx.user.name or "",
                **_fields(body),
            )
            return {"data": ScheduleOut.model_validate(schedule)}

    @api.delete(
        "/{target_name}/schedules/{name}",
        response_model=MessageResponse,
        operation_id=f"delete_{kind}_schedule",
    )
    def delete_schedule(target_name: str, name: str, ctx: NamespaceAuth):
        """Delete a schedule."""
        for db in get_db_session(ctx.namespace):
            schedule_service.delete_schedule(db, target(db, target_name), name)
            return {"message": "Schedule deleted"}


_add_routes(router, "play")
_add_routes(workflow_router, "workflow")
