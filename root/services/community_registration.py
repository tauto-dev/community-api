"""Community registration: the first user becomes admin; later ones need an invitation."""

import bcrypt
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from root.services import community
from root.services.invitation_claim import claim_invitation, drop_tenant_member
from root.services.tenant_provisioner import TenantProvisioner
from shared.database import ROOT_DB_NAME
from shared.database.locks import lock_key, try_advisory_lock
from shared.models.User import User
from shared.observability.logging import get_logger

logger = get_logger(__name__)

CLOSED = "registration_closed"
# One stable code for every invitation the claim refuses (unknown, used, expired, wrong
# inviter, closed namespace): the invite page shows "link no longer valid" on it.
INVITATION_INVALID = "invitation_invalid"


def _closed() -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=CLOSED)


def register_first_or_invited(
    db: Session, *, email: str, name: str, password: str, invitation_token: str | None
) -> User:
    """Create the user (committed) or raise; a failed attempt leaves nothing behind."""
    hashed = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    user = User(name=name, email=email, password=hashed, email_verified=True)

    if invitation_token:
        db.add(user)
        try:
            db.flush()  # id for the claim; committed (or rolled back) with it
            claim_invitation(db, invitation_token, user)
        except HTTPException as exc:
            db.rollback()
            if exc.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR:
                raise
            logger.info("community.invitation_refused", reason=exc.detail)
            raise HTTPException(exc.status_code, INVITATION_INVALID) from exc
        except BaseException:
            db.rollback()
            raise
        return user

    if db.query(User).first() is not None:
        raise _closed()

    with try_advisory_lock(ROOT_DB_NAME, lock_key("community:first-user")) as won:
        if not won:
            raise _closed()
        db.rollback()  # fresh snapshot: a winner just before us may have committed
        if db.query(User).first() is not None:
            raise _closed()
        seeding = False
        try:
            namespace = community.get_namespace(db)
            db.add(user)
            db.flush()
            user.namespaces.append(namespace)
            seeding = True  # a partial seed leaves rows too: clean up whenever it ran
            TenantProvisioner().create_initial_admin(namespace.name, user.name, user.id)
            db.commit()
        except BaseException:
            db.rollback()
            if seeding:
                drop_tenant_member(namespace.name, user.name, user.id)
            raise
    logger.info("community.first_user_registered", user=user.id)
    return user
