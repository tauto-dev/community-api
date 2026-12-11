"""
Hosts routes for tenant API.
FastAPI implementation.
"""

from typing import cast

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import or_

from shared.database.serializer import serialize
from shared.database.session import get_db_session
from shared.database.sorting import apply_sort
from shared.observability.logging import get_logger
from shared.web.schemas import (
    DataResponse,
    PaginatedResponse,
)
from tenant.models.Host import Host
from tenant.models.HostFact import HostFact
from tenant.models.HostFactHistory import HostFactHistory
from tenant.schemas.hosts import HostFactChangeOut, HostFactOut, HostOut, HostSummary
from tenant.utils.auth_context import NamespaceAuth

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/hosts", tags=["hosts"])


@router.get("", response_model=PaginatedResponse[HostSummary])
def get_all_hosts(
    ctx: NamespaceAuth,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: str | None = Query(None),
    sort_by: str = Query("createdAt"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
):
    """Get all hosts."""
    for db in get_db_session(ctx.namespace):
        query = db.query(Host)

        if search:
            query = query.filter(
                or_(
                    Host.name.ilike(f"%{search}%"),
                    Host.description.ilike(f"%{search}%"),
                    Host.hostname.ilike(f"%{search}%"),
                    Host.ip.ilike(f"%{search}%"),
                )
            )

        total_count = query.count()

        if total_count == 0:
            return {
                "data": [],
                "meta": {"total_count": 0, "page": page, "page_size": page_size},
            }

        query = apply_sort(query, Host, sort_by, order, allowed=HostSummary.model_fields)

        hosts: list[Host] = query.limit(page_size).offset((page - 1) * page_size).all()

        serialized_hosts = cast(
            list[dict],
            serialize(hosts, include=HostSummary.model_fields),
        )

        # Fold in the latest gathered OS snapshot so the list can show an
        # out-of-date badge without a second round-trip. Hosts with no facts
        # yet just carry nulls.
        names = [h.name for h in hosts]
        facts_by_name = (
            {f.host_name: f for f in db.query(HostFact).filter(HostFact.host_name.in_(names)).all()}
            if names
            else {}
        )
        for row in serialized_hosts:
            row_name = row.get("name")
            hf = facts_by_name.get(row_name) if isinstance(row_name, str) else None
            row["os_name"] = hf.os_name if hf else None
            row["os_version"] = hf.os_version if hf else None
            row["eol_status"] = hf.eol_status if hf else None
            row["eol_date"] = hf.eol_date.isoformat() if hf and hf.eol_date else None

        return {
            "data": serialized_hosts,
            "meta": {
                "total_count": total_count,
                "page": page,
                "page_size": page_size,
            },
        }


@router.get("/{name}", response_model=DataResponse[HostOut])
def get_host(
    name: str,
    ctx: NamespaceAuth,
):
    """Get a specific host."""
    for db in get_db_session(ctx.namespace):
        host = db.query(Host).filter_by(name=name).first()
        if not host:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Host not found")

        return {"data": serialize(host, include=HostOut.model_fields)}


@router.get("/{name}/facts", response_model=DataResponse[HostFactOut])
def get_host_facts(
    name: str,
    ctx: NamespaceAuth,
):
    """Latest gathered system facts for a host (OS, kernel, uptime, Tailscale IP,
    out-of-date status). 404 until a play has run against it with fact gathering
    enabled."""
    for db in get_db_session(ctx.namespace):
        fact = db.query(HostFact).filter_by(host_name=name).first()
        if not fact:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No gathered facts for this host yet",
            )
        return {"data": serialize(fact, include=HostFactOut.model_fields)}


@router.get("/{name}/facts/history", response_model=PaginatedResponse[HostFactChangeOut])
def get_host_fact_history(
    name: str,
    ctx: NamespaceAuth,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """What changed in a host's gathered facts, newest first. Each entry is a
    run whose facts differed from the previous snapshot (the first capture
    has no changes). Empty until a play has gathered facts on the host."""
    for db in get_db_session(ctx.namespace):
        query = db.query(HostFactHistory).filter_by(host_name=name)
        total_count = query.count()
        rows = (
            query.order_by(HostFactHistory.id.desc())
            .limit(page_size)
            .offset((page - 1) * page_size)
            .all()
        )
        return {
            "data": serialize(rows, include=HostFactChangeOut.model_fields),
            "meta": {"total_count": total_count, "page": page, "page_size": page_size},
        }
