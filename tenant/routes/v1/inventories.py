"""
Inventories routes for tenant API.
FastAPI implementation.
"""

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Query, status
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import selectinload

from shared.database.serializer import serialize
from shared.database.session import get_db_session
from shared.database.sorting import apply_sort
from shared.observability.logging import get_logger
from shared.web.schemas import (
    BulkDeleteRequest,
    BulkDeleteResponse,
    DataResponse,
    MessageResponse,
    NamedMessageResponse,
    PaginatedResponse,
)
from tenant.models.Host import Host
from tenant.models.Inventory import Inventory
from tenant.schemas.inventories import (
    InventoryCreateForm,
    InventoryOut,
    InventorySummary,
    InventoryUpdateForm,
)
from tenant.services.inventory_groups import require_inventory_groups
from tenant.services.known_hosts import require_known_hosts
from tenant.services.resource_versioning import record_version
from tenant.services.vars_yaml import require_vars_yaml
from tenant.utils.auth_context import NamespaceAuth

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/inventories", tags=["inventories"])


@router.get("", response_model=PaginatedResponse[InventorySummary])
def get_all_inventories(
    ctx: NamespaceAuth,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: str | None = Query(None),
    sort_by: str = Query("createdAt"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
):
    """Get all inventories."""
    for db in get_db_session(ctx.namespace):
        query = db.query(Inventory)

        if search:
            query = query.filter(
                or_(
                    Inventory.name.ilike(f"%{search}%"),
                    Inventory.description.ilike(f"%{search}%"),
                )
            )

        total_count = query.count()

        if total_count == 0:
            return {
                "data": [],
                "meta": {"total_count": 0, "page": page, "page_size": page_size},
            }

        query = apply_sort(query, Inventory, sort_by, order, allowed=InventorySummary.model_fields)

        inventories: list[Inventory] = (
            query.options(selectinload(Inventory.hosts))
            .limit(page_size)
            .offset((page - 1) * page_size)
            .all()
        )

        return {
            "data": serialize(inventories, include=InventorySummary.model_fields),
            "meta": {
                "total_count": total_count,
                "page": page,
                "page_size": page_size,
            },
        }


@router.get("/{name}", response_model=DataResponse[InventoryOut])
def get_inventory(
    name: str,
    ctx: NamespaceAuth,
):
    """Get a specific inventory."""
    for db in get_db_session(ctx.namespace):
        inventory = db.query(Inventory).filter_by(name=name).first()
        if not inventory:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Inventory not found")

        return {"data": serialize(inventory, include=InventoryOut.model_fields)}


@router.post("", response_model=NamedMessageResponse, status_code=status.HTTP_201_CREATED)
def create_inventory(ctx: NamespaceAuth, data: Annotated[InventoryCreateForm, Form()]):
    """Create a new inventory."""
    name, description, hosts = data.name, data.description, data.hosts
    environment, groups = data.environment, data.groups
    known_hosts = require_known_hosts(data.known_hosts)
    for db in get_db_session(ctx.namespace):
        if db.query(Inventory).filter_by(name=name).first():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Inventory already exists"
            )

        host_objects = []
        for host_name in hosts:
            host = db.query(Host).filter_by(name=host_name).first()
            if host:
                host_objects.append(host)

        inventory = Inventory(
            name=name,
            description=description,
            environment=require_vars_yaml(environment),
            groups=require_inventory_groups(groups, [h.name for h in host_objects]),
            known_hosts=known_hosts,
            hosts=host_objects,
            createdBy=ctx.user.name or "",
        )

        try:
            db.add(inventory)
            db.flush()
            record_version(db, inventory, "inventories", "create", ctx.user.name)
            db.commit()
        except Exception as e:
            logger.error("inventories.failed_create_inventory", error=e)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to create inventory",
            ) from e

        return {"message": "Inventory created", "name": name}


@router.post("/{name}", response_model=MessageResponse)
def update_inventory(name: str, ctx: NamespaceAuth, data: Annotated[InventoryUpdateForm, Form()]):
    """Update an existing inventory."""
    new_name, description, hosts = data.name, data.description, data.hosts
    environment, groups = data.environment, data.groups
    known_hosts = require_known_hosts(data.known_hosts)
    for db in get_db_session(ctx.namespace):
        inventory = db.query(Inventory).filter_by(name=name).first()
        if not inventory:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Inventory not found")

        if new_name and new_name != inventory.name:
            if db.query(Inventory).filter_by(name=new_name).first():
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT, detail="Inventory already exists"
                )
            inventory.name = new_name

        inventory.description = description

        inventory.environment = require_vars_yaml(environment)

        if hosts:
            host_list = hosts.split(",")
            new_hosts_set = set(host_list)
            current_hosts_set = set(host.name for host in inventory.hosts)
            hosts_to_add = new_hosts_set - current_hosts_set
            hosts_to_remove = current_hosts_set - new_hosts_set

            for host_name in hosts_to_add:
                unique_host = db.query(Host).filter_by(name=host_name).first()
                if not unique_host:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"Host {host_name} does not exist",
                    )
                inventory.hosts.append(unique_host)

            inventory.hosts = [host for host in inventory.hosts if host.name not in hosts_to_remove]

        inventory.groups = require_inventory_groups(groups, [h.name for h in inventory.hosts])
        inventory.known_hosts = known_hosts
        inventory.updatedBy = ctx.user.name or ""

        try:
            db.merge(inventory)
            db.flush()
            record_version(db, inventory, "inventories", "update", ctx.user.name)
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Inventory already exists"
            ) from exc
        except Exception as e:
            logger.error("inventories.failed_update_inventory", error=e)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Error encountered while trying to update inventory",
            ) from e

        return {"message": "Inventory updated successfully"}


@router.delete(
    "/bulk",
    response_model=BulkDeleteResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete multiple inventories by name",
)
def bulk_delete_inventories(
    body: BulkDeleteRequest,
    ctx: NamespaceAuth,
) -> BulkDeleteResponse:
    """Delete multiple inventories in one request.

    Returns a list of deleted inventory names and a map of any errors encountered.
    """
    deleted: list[str] = []
    errors: dict[str, str] = {}

    for db in get_db_session(ctx.namespace):
        for name in body.names:
            inventory = db.query(Inventory).filter_by(name=name).first()
            if inventory is None:
                errors[name] = "Not found"
                continue
            try:
                db.delete(inventory)
                db.commit()
                deleted.append(name)
            except Exception as e:
                db.rollback()
                logger.error("inventories.failed_bulk_delete_inventory", name=name, error=e)
                errors[name] = str(e)

    return BulkDeleteResponse(deleted=deleted, errors=errors)


@router.delete("/{name}", response_model=MessageResponse)
def delete_inventory(
    name: str,
    ctx: NamespaceAuth,
):
    """Delete an inventory."""
    for db in get_db_session(ctx.namespace):
        inventory = db.query(Inventory).filter_by(name=name).first()
        if not inventory:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Inventory not found")

        try:
            db.delete(inventory)
            db.commit()
        except Exception as e:
            logger.error("inventories.failed_delete_inventory", error=e)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to delete inventory",
            ) from e

        return {"message": "Inventory deleted"}


@router.delete("", response_model=MessageResponse)
def delete_all_inventories(
    ctx: NamespaceAuth,
):
    """Delete all inventories."""
    for db in get_db_session(ctx.namespace):
        try:
            # One statement, one transaction: the host links and versions
            # cascade in the database, and plays keep running with no inventory.
            deleted = db.query(Inventory).delete(synchronize_session=False)
            db.commit()
        except SQLAlchemyError as e:
            db.rollback()
            logger.error("inventories.failed_delete_inventories", error=e)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Error encountered while trying to delete inventories",
            ) from e
        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="No inventories found in database"
            )

        return {"message": "Inventories deleted successfully"}
