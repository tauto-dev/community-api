"""Session issuance hooks: refuse disabled accounts, record daily activity.

Every full session token is minted at one of four sites (login via
``check_2fa_requirement``, 2FA verify, refresh, tenant SSO sign-in). Each calls
``ensure_enabled`` before and ``mark_active`` after issuing.
"""

from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from shared.models.UserActivityDaily import UserActivityDaily
from shared.observability.logging import get_logger

logger = get_logger(__name__)


def ensure_enabled(user) -> None:
    """Refuse a user a platform admin has disabled."""
    if getattr(user, "disabled_at", None) is not None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account disabled")


def mark_active(db: Session, user_id: int) -> None:
    """Record that *user_id* was active today (UTC). Idempotent.

    Runs in its own session so it never commits or rolls back the caller's
    work. On PostgreSQL that session uses the ``NullPool`` lock engine, not
    the request pool: a sign-in already holds one pooled connection, and
    asking the same pool for a second one is how a busy pool deadlocks (see
    ``shared/database/locks.py``). A failure is logged and swallowed: activity
    is a metric, not a reason to refuse a sign-in.
    """
    try:
        bind = db.get_bind()
        if bind.dialect.name == "postgresql":
            from shared.database import ROOT_DB_NAME, DatabaseManager

            bind = DatabaseManager.get_lock_engine(ROOT_DB_NAME)
        insert = pg_insert if bind.dialect.name == "postgresql" else sqlite_insert
        stmt = (
            insert(UserActivityDaily)
            .values(user_id=user_id, day=datetime.now(UTC).date())
            .on_conflict_do_nothing()
        )
        with Session(bind=bind) as session:
            session.execute(stmt)
            session.commit()
    except Exception as e:  # noqa: BLE001 — metric only, never block a sign-in
        logger.warning("activity.mark_active_failed", user_id=user_id, error=str(e))
