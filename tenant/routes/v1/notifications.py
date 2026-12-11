"""
Notification targets: webhooks, Slack and email told when runs finish.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException, Query, status
from redis.exceptions import RedisError

from shared.cache import rate_limit_core
from shared.database.session import get_db_session
from shared.web.schemas import DataResponse, MessageResponse, PaginatedResponse
from tenant.schemas.notifications import NotificationIn, NotificationOut
from tenant.services import notification_service, run_notifications
from tenant.utils.auth_context import NamespaceAuth, TenantDB

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])


@router.get("", response_model=PaginatedResponse[NotificationOut])
def list_notifications(
    ctx: NamespaceAuth,
    db: TenantDB,
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
):
    """List notification targets by name."""
    from tenant.models.NotificationTarget import NotificationTarget

    query = db.query(NotificationTarget)
    total = query.count()
    rows = (
        query.order_by(NotificationTarget.name)
        .limit(page_size)
        .offset((page - 1) * page_size)
        .all()
    )
    return {
        "data": [notification_service.to_out(t, db) for t in rows],
        "meta": {"total_count": total, "page": page, "page_size": page_size},
    }


@router.post("", response_model=DataResponse[NotificationOut], status_code=status.HTTP_201_CREATED)
def create_notification(body: NotificationIn, ctx: NamespaceAuth):
    """Create a notification target."""
    for db in get_db_session(ctx.namespace):
        target = notification_service.create_target(db, body, ctx.user.name or "")
        return {"data": notification_service.to_out(target, db)}


@router.post("/{name}", response_model=DataResponse[NotificationOut])
def update_notification(name: str, body: NotificationIn, ctx: NamespaceAuth):
    """Update a notification target; omitted url/secret keep the saved ones."""
    for db in get_db_session(ctx.namespace):
        target = notification_service.update_target(db, name, body, ctx.user.name or "")
        return {"data": notification_service.to_out(target, db)}


@router.delete("/{name}", response_model=MessageResponse)
def delete_notification(name: str, ctx: NamespaceAuth):
    """Delete a notification target."""
    for db in get_db_session(ctx.namespace):
        notification_service.delete_target(db, name)
        return {"message": "Notification deleted"}


TEST_SENDS_PER_MINUTE = 10


def _test_allowed(namespace: str) -> bool:
    """Cap test sends per namespace: each one can email up to 20 addresses.

    Keyed by namespace, not IP: the caller's IP is the front server's. Fails
    open on a Redis outage, since this is an abuse cap and not an auth check.
    """
    try:
        allowed, _, _ = rate_limit_core.RateLimiter().check(
            f"notification_test:{namespace}", TEST_SENDS_PER_MINUTE, 60
        )
    except RedisError:
        return True
    return allowed


@router.post("/{name}/test", response_model=MessageResponse)
def test_notification(name: str, ctx: NamespaceAuth):
    """Send a sample "failed run" event to the target, and report the outcome."""
    if not _test_allowed(ctx.namespace):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many test notifications; try again in a minute",
        )
    for db in get_db_session(ctx.namespace):
        target = notification_service.get_target(db, name)
        sample = SimpleNamespace(
            name="test-run",
            status="failed",
            play=SimpleNamespace(name="example-play"),
            runnedBy=ctx.user.name or "",
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
            duration_seconds=0.0,
            termination_reason=None,
            scm_revision="",
        )
        event = run_notifications.build_event(ctx.namespace, sample)
        event["test"] = True
        secrets = run_notifications.decrypt_secrets(db, target)
        try:
            # Plain def handler: FastAPI runs it in its thread pool, so the
            # blocking deliver() (asyncio.run / email client) is fine here.
            run_notifications.deliver(target, secrets, event)
        except Exception as e:  # noqa: BLE001 — the reason is the answer here
            error = run_notifications.delivery_error(e)
            run_notifications.record_delivery(db, target.id, error)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Delivery failed: {error}"
            ) from e
        run_notifications.record_delivery(db, target.id, None)
        return {"message": "Test notification sent"}
