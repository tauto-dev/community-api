"""
Audit log: who did what in this namespace. Read-only; needs ``security: r``
(``audit`` is an alias, see ``tenant.utils.auth_permissions``).
"""

import csv
import io
from datetime import datetime

from fastapi import APIRouter, Query
from fastapi.responses import Response
from sqlalchemy.orm import Query as OrmQuery

from shared.database.session import get_db_session
from shared.web.schemas import PaginatedResponse, ResponseModel
from tenant.models.AuditEvent import AuditEvent
from tenant.utils.auth_context import NamespaceAuth

router = APIRouter(prefix="/api/v1/audit", tags=["audit"])

EXPORT_LIMIT = 10_000


class AuditEventOut(ResponseModel):
    at: datetime
    actor: str
    action: str
    resource_type: str
    resource_name: str
    detail: str = ""
    request_id: str = ""


def _filtered(
    query: OrmQuery,
    actor: str | None,
    action: str | None,
    resource_type: str | None,
    search: str | None,
    since: datetime | None,
    until: datetime | None,
) -> OrmQuery:
    if actor:
        query = query.filter(AuditEvent.actor == actor)
    if action:
        query = query.filter(AuditEvent.action == action)
    if resource_type:
        query = query.filter(AuditEvent.resource_type == resource_type)
    if search:
        query = query.filter(AuditEvent.resource_name.ilike(f"%{search}%"))
    if since:
        query = query.filter(AuditEvent.at >= since)
    if until:
        query = query.filter(AuditEvent.at < until)
    return query.order_by(AuditEvent.at.desc(), AuditEvent.id.desc())


def _out(row: AuditEvent) -> AuditEventOut:
    return AuditEventOut.model_validate(row, from_attributes=True)


@router.get("", response_model=PaginatedResponse[AuditEventOut])
def list_audit_events(
    ctx: NamespaceAuth,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    actor: str | None = Query(None, max_length=128),
    action: str | None = Query(None, max_length=32),
    resource_type: str | None = Query(None, max_length=64),
    search: str | None = Query(None, max_length=255, description="Part of the resource name"),
    since: datetime | None = Query(None),
    until: datetime | None = Query(None),
):
    """Audit events, newest first."""
    for db in get_db_session(ctx.namespace):
        query = _filtered(db.query(AuditEvent), actor, action, resource_type, search, since, until)
        total = query.order_by(None).count()
        rows = query.offset((page - 1) * page_size).limit(page_size).all()
        return {
            "data": [_out(r) for r in rows],
            "meta": {"total_count": total, "page": page, "page_size": page_size},
        }


@router.get("/export", response_class=Response)
def export_audit_events(
    ctx: NamespaceAuth,
    actor: str | None = Query(None, max_length=128),
    action: str | None = Query(None, max_length=32),
    resource_type: str | None = Query(None, max_length=64),
    search: str | None = Query(None, max_length=255),
    since: datetime | None = Query(None),
    until: datetime | None = Query(None),
):
    """The same events as CSV (newest first, at most 10 000 rows)."""
    for db in get_db_session(ctx.namespace):
        query = _filtered(db.query(AuditEvent), actor, action, resource_type, search, since, until)
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        fields = list(AuditEventOut.model_fields)
        writer.writerow(fields)
        for row in query.limit(EXPORT_LIMIT):
            # A leading = + - @ makes spreadsheets run the cell as a formula.
            writer.writerow(
                [
                    f"'{v}" if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v
                    for v in (getattr(row, f) for f in fields)
                ]
            )
        return Response(
            content=buffer.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="audit-{ctx.namespace}.csv"'},
        )
