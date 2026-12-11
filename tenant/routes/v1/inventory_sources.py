"""
Inventory sources: a cloud inventory plugin synced into an inventory.

Nested under the inventory so the ``inventories`` permission covers them.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, status

from shared.database.session import get_db_session
from shared.web.schemas import DataResponse, MessageResponse, PaginatedResponse
from tenant.routes.v1.play_actions import run_launch_limit
from tenant.schemas.inventory_sources import (
    InventorySourceIn,
    InventorySourceOut,
    SyncedHostOut,
    SyncStarted,
)
from tenant.services import inventory_source_service as sources
from tenant.services.inventory_sync import start_sync
from tenant.utils.auth_context import NamespaceAuth

router = APIRouter(prefix="/api/v1/inventories", tags=["inventory sources"])


@router.get("/{inventory}/source", response_model=DataResponse[InventorySourceOut])
def get_source(inventory: str, ctx: NamespaceAuth):
    """The inventory's source and its last sync."""
    for db in get_db_session(ctx.namespace):
        return {"data": sources.source_out(sources.get_source(db, inventory))}


@router.post("/{inventory}/source", response_model=DataResponse[InventorySourceOut])
def put_source(inventory: str, body: InventorySourceIn, ctx: NamespaceAuth):
    """Create or replace the inventory's source; saving re-arms its schedule from now."""
    for db in get_db_session(ctx.namespace):
        source = sources.put_source(db, inventory, body, ctx.user.name or "")
        return {"data": sources.source_out(source)}


@router.delete("/{inventory}/source", response_model=MessageResponse)
def delete_source(inventory: str, ctx: NamespaceAuth):
    """Remove the source and its synced hosts."""
    for db in get_db_session(ctx.namespace):
        sources.delete_source(db, inventory)
        return {"message": "Inventory source deleted"}


@router.post(
    "/{inventory}/source/sync",
    response_model=SyncStarted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(run_launch_limit)],
)
def sync_source(inventory: str, ctx: NamespaceAuth):
    """Sync the source now; the sync is a run, shown with the others."""
    for db in get_db_session(ctx.namespace):
        source_id = sources.get_source(db, inventory).id
    result = start_sync(ctx.namespace, source_id, ctx.user.name or "")
    if not result.success:
        raise HTTPException(status_code=result.status_code, detail=result.message)
    return {"message": "Inventory sync started", "run_name": result.run_name}


@router.get("/{inventory}/source/hosts", response_model=PaginatedResponse[SyncedHostOut])
def list_synced_hosts(
    inventory: str,
    ctx: NamespaceAuth,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
):
    """The hosts of the last sync, read-only."""
    for db in get_db_session(ctx.namespace):
        source = sources.get_source(db, inventory)
        rows, total = sources.synced_hosts(source, (page - 1) * page_size, page_size)
        return {
            "data": rows,
            "meta": {"total_count": total, "page": page, "page_size": page_size},
        }
