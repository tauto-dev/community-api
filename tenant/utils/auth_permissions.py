"""Mapping a request (method + resource) to the permission it needs."""

from fastapi import HTTPException, Request, status

from shared.models.APIToken import APIToken
from shared.observability.logging import get_logger

logger = get_logger(__name__)


RESOURCE_ALIASES = {
    "users": "namespace_users",
    "blueprints": "roles",
    # Reading the audit log is a security permission (admins have it).
    "audit": "security",
    # A workflow's runs are read with the workflow permission.
    "workflow-runs": "workflows",
    # Webhooks decide when a play runs, like editing it.
    "webhooks": "plays",
}


# /plays/{name}/<action> paths that act on runs, not on the play.
_PLAY_RUN_ACTIONS = {"run", "cancel"}


# JWT roles store compact flags ("r"/"w"/"d"); API tokens store action names.
_JWT_PERMISSION_MAP = {"GET": "r", "POST": "w", "PUT": "w", "PATCH": "w", "DELETE": "d"}


_API_TOKEN_PERMISSION_MAP = {
    "GET": "read",
    "HEAD": "read",
    "POST": "write",
    "PUT": "write",
    "PATCH": "write",
    "DELETE": "delete",
}


def _resource_index(path_parts: list[str]) -> int:
    """Return the index of the resource segment in a split path.

    Handles both legacy (/api/<resource>) and versioned (/api/v<N>/<resource>)
    paths transparently.
    """
    if not path_parts or path_parts[0] != "api":
        return 0
    # /api/v1/resource  ->  index 2
    if len(path_parts) > 2 and path_parts[1].startswith("v") and path_parts[1][1:].isdigit():
        return 2
    # /api/resource  ->  index 1
    return 1


def resolve_blueprint_name(path: str) -> str:
    """Resolve request path to canonical permission resource name."""
    path_parts = path.strip("/").split("/")
    idx = _resource_index(path_parts)
    blueprint = path_parts[idx] if idx < len(path_parts) else path_parts[0]
    return RESOURCE_ALIASES.get(blueprint, blueprint)


def resolve_permission_blueprints(path: str) -> list[str]:
    """
    Resolve one or more permission blueprint candidates for a request path.

    For version routes, use the underlying resource permission
    (/api/v1/versions/plays/{name} -> "plays").
    """
    path_parts = path.strip("/").split("/")
    idx = _resource_index(path_parts)

    # /api[/vN]/versions/<resource_type>/...
    if idx < len(path_parts) and path_parts[idx] == "versions" and len(path_parts) > idx + 1:
        resource_type = RESOURCE_ALIASES.get(path_parts[idx + 1], path_parts[idx + 1])
        return [resource_type]

    # Launching or cancelling a play's run is a runs permission, so a role can
    # run plays it may not edit (and so not change the play's launch locks).
    if (
        idx + 2 < len(path_parts)
        and path_parts[idx] == "plays"
        and path_parts[idx + 2] in _PLAY_RUN_ACTIONS
    ):
        return ["runs"]

    # Same for workflows: launching or cancelling one is a runs permission.
    # Approving or denying a step is its own permission ("approvals"), so the
    # people who run a workflow need not be the ones who let it go on.
    if idx + 2 < len(path_parts):
        resource, action = path_parts[idx], path_parts[idx + 2]
        if (resource, action) in (("workflows", "launch"), ("workflow-runs", "cancel")):
            return ["runs"]
        if resource == "workflow-runs" and action == "approvals":
            return ["approvals"]

    return [resolve_blueprint_name(path)]


def _check_api_token_permission(request: Request, api_token: APIToken) -> None:
    """Authorize an API-token request against the token's permission matrix."""
    required_action = _API_TOKEN_PERMISSION_MAP.get(request.method)
    if required_action is None:
        raise HTTPException(
            status_code=status.HTTP_405_METHOD_NOT_ALLOWED,
            detail="Unsupported method",
        )

    blueprints = resolve_permission_blueprints(request.url.path)
    if not any(api_token.has_permission(blueprint, required_action) for blueprint in blueprints):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"API token lacks '{required_action}' permission for any of: {', '.join(blueprints)}",
        )


def can_read_workflows(ctx) -> bool:
    """Whether the caller may see workflows and their runs (``workflows: r``).

    For a route gated on another resource that also shows workflow data, as the
    topology does: an API token by its own matrix, a member by their roles.
    """
    from shared.security.namespace_rbac import has_resource_permission

    if getattr(ctx, "api_token", None) is not None:
        return bool(ctx.api_token.has_permission("workflows", "read"))
    return has_resource_permission(ctx.user, "workflows", "r")


def can_write_workflows(ctx) -> bool:
    """Whether the caller may change workflows (``workflows: w``), for a route
    gated on another resource that also writes into them (a play's save)."""
    from shared.security.namespace_rbac import has_resource_permission

    if getattr(ctx, "api_token", None) is not None:
        return bool(ctx.api_token.has_permission("workflows", "write"))
    return has_resource_permission(ctx.user, "workflows", "w")
