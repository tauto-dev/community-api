"""Notification target write operations used by ``tenant/routes/v1/notifications.py``.

URLs and HMAC secrets are Fernet-encrypted before they reach the database and
are never returned or logged.
"""

from urllib.parse import urlparse

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shared.crypto.fernet import cipher_for_session
from shared.env import is_community
from shared.observability.logging import get_logger
from shared.web.outbound import assert_public_url
from tenant.models.NotificationTarget import NotificationTarget
from tenant.models.Play import Play
from tenant.schemas.notifications import NotificationIn

logger = get_logger(__name__)


def to_out(target: NotificationTarget, db: Session) -> dict:
    url = cipher_for_session(db).decrypt(target.url.encode()).decode() if target.url else ""
    return {
        "name": target.name,
        "type": target.type,
        "url_host": urlparse(url).hostname or "",
        "has_secret": bool(target.secret),
        "emails": [e for e in target.emails.split(",") if e],
        "events": [e for e in target.events.split(",") if e],
        "plays": sorted(p.name for p in target.plays),
        "enabled": target.enabled,
        "last_status": target.last_status,
        "last_error": target.last_error,
        "last_attempt_at": target.last_attempt_at,
        "createdBy": target.createdBy,
        "createdAt": target.createdAt,
        "updatedBy": target.updatedBy,
        "updatedAt": target.updatedAt,
    }


def get_target(db: Session, name: str) -> NotificationTarget:
    target = db.query(NotificationTarget).filter_by(name=name).first()
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    return target


def _apply(
    db: Session, target: NotificationTarget, body: NotificationIn, *, creating: bool
) -> None:
    if body.type == "email" and is_community():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="email_notifications_unavailable",
        )
    cipher = cipher_for_session(db)
    target.name = body.name.strip()
    target.type = body.type
    target.events = ",".join(dict.fromkeys(body.events))
    target.enabled = body.enabled
    if body.type == "email":
        if not body.emails:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Add at least one email"
            )
        target.emails = ",".join(str(e) for e in body.emails)
        target.url = target.secret = ""
    else:
        target.emails = ""
        if body.url is not None:
            target.url = cipher.encrypt(
                assert_public_url(body.url.strip(), "URL").encode()
            ).decode()
        elif creating or not target.url:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="URL is required"
            )
        if body.type == "slack":
            target.secret = ""
        elif body.secret is not None:
            target.secret = cipher.encrypt(body.secret.encode()).decode() if body.secret else ""
    plays = db.query(Play).filter(Play.name.in_(body.plays)).all() if body.plays else []
    missing = set(body.plays) - {p.name for p in plays}
    if missing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Play not found: {', '.join(sorted(missing))}",
        )
    target.plays = plays


def _commit(db: Session, action: str) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Notification already exists"
        ) from exc
    except Exception as exc:
        db.rollback()
        logger.exception("notification_service.save_failed", action=action)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to {action} notification",
        ) from exc


def create_target(db: Session, body: NotificationIn, user: str) -> NotificationTarget:
    target = NotificationTarget(createdBy=user)
    _apply(db, target, body, creating=True)
    db.add(target)
    _commit(db, "create")
    return target


def update_target(db: Session, name: str, body: NotificationIn, user: str) -> NotificationTarget:
    target = get_target(db, name)
    _apply(db, target, body, creating=False)
    target.updatedBy = user
    _commit(db, "update")
    return target


def delete_target(db: Session, name: str) -> None:
    db.delete(get_target(db, name))
    _commit(db, "delete")
