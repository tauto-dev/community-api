"""
Blueprint/resource catalog routes for tenant API.

Used by frontend role forms to build endpoint permission matrices.
"""

from fastapi import APIRouter

from shared.web.schemas import DataResponse
from tenant.services.permissions_catalog import get_role_blueprint_types
from tenant.utils.auth_context import NamespaceAuth

router = APIRouter(prefix="/api/v1/blueprints", tags=["blueprints"])


@router.get("", response_model=DataResponse[list[str]])
def list_blueprints(ctx: NamespaceAuth):
    """Return available endpoint/resource blueprints for role configuration."""
    _ = ctx
    return {"data": get_role_blueprint_types()}
