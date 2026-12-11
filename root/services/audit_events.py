"""Write and prune ``admin_audit_events`` rows (the platform audit log).

The admin console's actions and the root API's sign-ins both land here.
``record`` only adds the row to *db*: the caller commits it together with the
change it describes, so an action and its audit entry land or fail as one.
"""

from datetime import datetime, timedelta

import structlog
from fastapi import Request
from sqlalchemy.orm import Session

from root.models.AdminAuditEvent import AdminAuditEvent
from shared.env import env_int
from shared.models.User import User
from shared.observability.logging import get_logger
from shared.web.http import get_client_ip

logger = get_logger(__name__)

CLI_ACTOR = "cli"


def record(
    db: Session,
    actor: User | None,
    action: str,
    target_type: str,
    target_id: str | int,
    details: dict | None = None,
    request: Request | None = None,
) -> AdminAuditEvent:
    """Stage an audit row. ``actor=None`` means the operator CLI."""
    event = AdminAuditEvent(
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        actor_label=actor.email if actor else CLI_ACTOR,
        actor_user_id=actor.id if actor else None,
        details=details or {},
        request_id=structlog.contextvars.get_contextvars().get("request_id"),
        ip=get_client_ip(request) if request else None,
    )
    db.add(event)
    return event


def record_sign_in(
    db: Session, user: User, method: str, ip: str | None, *, failed: bool = False
) -> None:
    """Log a sign-in (or a wrong password for a known account) and commit it.

    Unknown emails are not logged here: that would store addresses of accounts
    that don't exist. Committed on its own, because a failed sign-in raises
    and the request session is rolled back. A failed write is logged and the
    sign-in goes on: the audit log must not lock everyone out.
    """
    try:
        db.add(
            AdminAuditEvent(
                action="auth.login_failed" if failed else "auth.login",
                target_type="user",
                target_id=str(user.id),
                actor_label=user.email,
                actor_user_id=user.id,
                # Same action as an admin console sign-in; `app` tells them apart.
                details={"method": method, "app": "customer"},
                request_id=structlog.contextvars.get_contextvars().get("request_id"),
                ip=ip,
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("audit.sign_in_record_failed", user=user.id, method=method)


def retention_days() -> int:
    """``AUDIT_RETENTION_DAYS`` (default 365); 0 keeps every row."""
    return max(env_int("AUDIT_RETENTION_DAYS", 365), 0)


def prune(db: Session, now: datetime, days: int) -> int:
    """Delete rows older than *days* (none when 0) and commit; return how many.

    Idempotent, so two replicas pruning at once only race to delete the same rows.
    """
    if days <= 0:
        return 0
    deleted = (
        db.query(AdminAuditEvent)
        .filter(AdminAuditEvent.created_at < now - timedelta(days=days))
        .delete(synchronize_session=False)
    )
    db.commit()
    return deleted
