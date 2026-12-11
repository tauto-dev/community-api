"""Community edition: the single built-in namespace, created at startup."""

from __future__ import annotations

import time

from sqlalchemy.orm import Session

from root.services.tenant_provisioner import NamespaceTaken, TenantProvisioner
from shared.database import ROOT_DB_NAME
from shared.database.locks import lock_key, try_advisory_lock
from shared.env import community_namespace, configured_frontend_url
from shared.models.Namespace import Namespace
from shared.observability.logging import get_logger

__all__ = ["ensure_namespace", "get_namespace", "invite_url"]

logger = get_logger(__name__)

# Above the 60 s provision timeout, so a loser outlasts a slow first provision.
_WAIT_S = 90.0
_POLL_S = 0.5


def _find(db: Session) -> Namespace | None:
    return db.query(Namespace).filter_by(name=community_namespace()).first()


def get_namespace(db: Session) -> Namespace:
    ns = _find(db)
    if ns is None:
        raise RuntimeError(f"community namespace {community_namespace()!r} is missing")
    return ns


def ensure_namespace(db: Session) -> Namespace:
    """Create the built-in namespace once, however many replicas start together.

    One loop: return the row if it exists; else try the lock and, if won,
    re-check and provision; else wait. A failed winner is taken over by a loser.
    """
    name = community_namespace()
    deadline = time.monotonic() + _WAIT_S
    while True:
        db.rollback()  # fresh snapshot each pass
        if (ns := _find(db)) is not None:
            return ns
        with try_advisory_lock(ROOT_DB_NAME, lock_key("community:bootstrap")) as won:
            if won:
                if (found := _find(db)) is not None:
                    return found
                try:
                    TenantProvisioner().provision_tenant(name)
                except NamespaceTaken:
                    logger.info("community.namespace_already_provisioned", namespace=name)
                ns = Namespace(name=name, createdBy="system", created_by_id=None)
                db.add(ns)
                db.commit()
                logger.info("community.namespace_created", namespace=name)
                return ns
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"community namespace {name!r} was not created within {_WAIT_S:.0f}s"
            )
        time.sleep(_POLL_S)


def invite_url(token: str) -> str:
    return f"{configured_frontend_url()}/authentication/invite/{token}"
