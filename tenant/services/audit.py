"""
Namespace audit log: who created, changed or deleted what, and who ran what.

A ``before_flush`` listener (``install``) turns every ORM create / update /
delete of an audited model into an ``AuditEvent`` row in the same flush, so a
change and its audit row commit or roll back together, and no route can forget
to log. Updates record the changed field *names* only: values can be secrets.

The actor comes from ``NamespaceContext`` (set per request by the auth
dependency, see ``set_actor``); a run uses its own ``runnedBy`` so scheduled
runs show ``schedule:<name>``. Writes that bypass the ORM (``query.update``,
used by the run status and cancel paths) are logged explicitly with ``record``.
"""

from __future__ import annotations

from contextvars import ContextVar
from functools import cache

import structlog
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

_actor: ContextVar[str | None] = ContextVar("tauto_audit_actor", default=None)

# Bookkeeping columns: changing only these is not a user change.
_IGNORED_FIELDS = frozenset(
    {
        "updatedAt",
        "updatedBy",
        "createdAt",
        "createdBy",
        "next_run_at",
        "last_run_at",
        "last_run_name",
        "last_error",
        "last_status",
        "last_attempt_at",
    }
)


def set_actor(name: str | None) -> None:
    """Who the rest of this request acts as (called by the auth dependency)."""
    _actor.set(name or None)


def current_actor() -> str:
    return _actor.get() or "system"


@cache
def _audited() -> dict[type, str]:
    from shared.models.KubernetesCluster import TenantKubernetesCluster
    from shared.models.NamespaceUser import NamespaceUser
    from shared.models.Role import Role
    from shared.models.ScimSeat import ScimSeat
    from tenant.models.ConnectedNetwork import ConnectedNetwork
    from tenant.models.Credential import Credential
    from tenant.models.Host import Host
    from tenant.models.Inventory import Inventory
    from tenant.models.NotificationTarget import NotificationTarget
    from tenant.models.Play import Play
    from tenant.models.Project import Project
    from tenant.models.Run import Run
    from tenant.models.Schedule import Schedule
    from tenant.models.Workflow import Workflow

    return {
        Credential: "credentials",
        Host: "hosts",
        Inventory: "inventories",
        Play: "plays",
        Project: "projects",
        ConnectedNetwork: "connected-networks",
        Role: "roles",
        NamespaceUser: "members",
        ScimSeat: "scim-seats",
        TenantKubernetesCluster: "runners",
        Schedule: "schedules",
        NotificationTarget: "notifications",
        Run: "runs",
        Workflow: "workflows",
    }


def _name(obj) -> str:
    is_schedule = type(obj).__name__ == "Schedule"
    play = (getattr(obj, "play", None) or getattr(obj, "workflow", None)) if is_schedule else None
    # SCIM seats have no name: their email is what identifies them.
    name = str(
        getattr(obj, "name", "") or getattr(obj, "email", "") or getattr(obj, "id", "") or ""
    )
    return f"{play.name}/{name}" if play is not None else name


def _event(action: str, resource_type: str, name: str, detail: str = "", actor: str | None = None):
    from tenant.models.AuditEvent import AuditEvent

    return AuditEvent(
        actor=(actor or current_actor())[:128],
        action=action,
        resource_type=resource_type,
        resource_name=name[:255],
        detail=detail[:1024],
        request_id=str(structlog.contextvars.get_contextvars().get("request_id", ""))[:64],
    )


def record(
    session: Session,
    action: str,
    resource_type: str,
    name: str,
    detail: str = "",
    *,
    actor: str | None = None,
) -> None:
    """Log what the ORM listener cannot see: a ``query.update`` write, or a
    sign-in. ``actor`` defaults to the request's."""
    session.add(_event(action, resource_type, name, detail, actor=actor))


def _changed_fields(obj) -> list[str]:
    state = inspect(obj)
    return sorted(
        attr.key
        for attr in state.attrs
        if attr.key not in _IGNORED_FIELDS and attr.history.has_changes()
    )


def _before_flush(session: Session, _flush_context, _instances) -> None:
    audited = _audited()
    events = []
    for obj in session.new:
        resource_type = audited.get(type(obj))
        if resource_type == "runs":
            events.append(_event("start", "runs", obj.name, actor=obj.runnedBy or None))
        elif resource_type:
            events.append(_event("create", resource_type, _name(obj)))
    for obj in session.dirty:
        resource_type = audited.get(type(obj))
        # Run rows change constantly (status, logs, timings): not user actions.
        if not resource_type or resource_type == "runs":
            continue
        changed = _changed_fields(obj)
        if changed:
            events.append(_event("update", resource_type, _name(obj), ", ".join(changed)))
    for obj in session.deleted:
        resource_type = audited.get(type(obj))
        if resource_type:
            events.append(_event("delete", resource_type, _name(obj)))
    for audit_event in events:
        session.add(audit_event)


def install() -> None:
    """Register the listener on every ORM session (idempotent)."""
    if not event.contains(Session, "before_flush", _before_flush):
        event.listen(Session, "before_flush", _before_flush)
