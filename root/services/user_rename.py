"""Renaming an account.

A username is a display name everywhere it is copied: tenant access is
matched on the account id (``NamespaceUser.user_id``), never on the name. The
copies are still updated so screens and audit stay readable, best effort: a
tenant that can't be reached keeps the old name for display, and since that
name grants nothing, whoever takes it next gains nothing.
"""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from shared.database.session import session_scope
from shared.models.Namespace import Namespace
from shared.models.NamespaceUser import NamespaceUser
from shared.models.User import User
from shared.observability.logging import get_logger

logger = get_logger(__name__)


def rename_user(db: Session, user: User, new_name: str) -> None:
    if db.query(User).filter(User.name == new_name, User.id != user.id).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Name already taken")
    old_name = user.name
    if new_name == old_name:
        return
    user.name = new_name
    db.query(Namespace).filter(Namespace.createdBy == old_name).update(
        {"createdBy": new_name}, synchronize_session=False
    )
    db.commit()

    for namespace in user.namespaces:
        if not namespace.name:
            continue
        try:
            with session_scope(namespace.name) as tenant_db:
                tenant_db.query(NamespaceUser).filter_by(user_id=user.id).update(
                    {"name": new_name}, synchronize_session=False
                )
                tenant_db.commit()
        except Exception:  # noqa: BLE001 — display-only copy; logged, never fatal
            logger.exception("users.rename_not_propagated", ns=namespace.name, user_id=user.id)
