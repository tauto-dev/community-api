"""
Topology routes for tenant API.
Returns all workspace resources and their relationships in a single call,
used by the frontend to render a visual canvas of the infrastructure.
"""

from collections.abc import AsyncIterator

from fastapi import APIRouter, Query
from fastapi.sse import EventSourceResponse, ServerSentEvent
from sqlalchemy.orm import joinedload, selectinload

from shared.database.session import get_db_session
from shared.observability.logging import get_logger
from shared.web.schemas import DataResponse
from tenant.models.Host import Host
from tenant.models.Inventory import Inventory
from tenant.models.Play import Play
from tenant.models.Run import Run
from tenant.schemas.topology import TopologyOut
from tenant.services.topology_events import topology_event_stream
from tenant.services.topology_workflows import tag_workflow_runs, topology_workflows
from tenant.utils.auth_context import NamespaceAuth
from tenant.utils.auth_permissions import can_read_workflows

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/topology", tags=["topology"])

ACTIVE_STATUSES = ["pending", "running"]


@router.get("/events", response_class=EventSourceResponse)
async def get_topology_events(ctx: NamespaceAuth) -> AsyncIterator[ServerSentEvent]:
    """Stream advisory topology invalidations for the authorized namespace.

    FastAPI's native SSE support (``response_class=EventSourceResponse``) requires
    the path operation itself to be an async generator — it inspects
    ``is_async_gen_callable`` and routes a plain coroutine through
    ``iterate_in_threadpool``, which raises ``'coroutine' object is not iterable``.
    FastAPI sets ``Cache-Control: no-cache`` and ``X-Accel-Buffering: no`` on the
    response itself.
    """
    async for event in topology_event_stream(ctx.namespace):
        yield event


@router.get("", response_model=DataResponse[TopologyOut])
def get_topology(
    ctx: NamespaceAuth,
    limit: int = Query(1000, ge=1, le=5000, description="Most nodes returned per type"),
):
    """Get the nodes and edges for the workspace topology canvas.

    Returns hosts, inventories, plays and active runs with the edges
    that connect them so the frontend can render a dependency graph. A graph
    needs its nodes together, so this is bounded rather than paged: at most
    *limit* of each type, with ``truncated`` set when more exist.
    """
    for db in get_db_session(ctx.namespace):
        # ── Query all resources (one extra row tells whether there were more) ──
        hosts = db.query(Host).order_by(Host.id).limit(limit + 1).all()
        inventories = (
            db.query(Inventory)
            .options(selectinload(Inventory.hosts))
            .order_by(Inventory.id)
            .limit(limit + 1)
            .all()
        )
        plays = (
            db.query(Play)
            .options(joinedload(Play.inventory), joinedload(Play.connected_network))
            .order_by(Play.id)
            .limit(limit + 1)
            .all()
        )

        # Only active runs
        runs = (
            db.query(Run)
            .options(joinedload(Run.play))
            .filter(Run.status.in_(ACTIVE_STATUSES))
            .order_by(Run.id)
            .limit(limit + 1)
            .all()
        )
        truncated = any(len(rows) > limit for rows in (hosts, inventories, plays, runs))
        hosts, inventories, plays, runs = (
            hosts[:limit],
            inventories[:limit],
            plays[:limit],
            runs[:limit],
        )

        # ── Serialize nodes ──────────────────────────────────────────
        host_nodes = [
            {
                "id": h.id,
                "name": h.name,
                "hostname": h.hostname,
                "ip": h.ip,
            }
            for h in hosts
        ]

        inventory_nodes = [
            {
                "id": inv.id,
                "name": inv.name,
                "description": inv.description,
                "hosts": sorted(h.name for h in inv.hosts),
            }
            for inv in inventories
        ]

        play_nodes = [
            {
                "id": p.id,
                "name": p.name,
                "description": p.description,
                "inventory": p.inventory.name if p.inventory else None,
                "connected_network": p.connected_network.name if p.connected_network else None,
                "connected_network_type": (
                    str(p.connected_network.type) if p.connected_network else None
                ),
                "survey": p.survey or [],
                "locked_launch_options": p.locked_launch_options or [],
            }
            for p in plays
        ]

        run_nodes = [
            {
                "id": r.id,
                "name": r.name,
                "play": r.play.name if r.play else None,
                "status": r.status,
                "runnedAt": r.runnedAt.isoformat() if r.runnedAt else None,
                "runnedBy": r.runnedBy,
            }
            for r in runs
        ]

        # ── Build edges ──────────────────────────────────────────────
        edges = []

        # host → inventory (from M2M)
        for inv in inventories:
            for h in inv.hosts:
                edges.append(
                    {
                        "source_type": "host",
                        "source_id": h.id,
                        "target_type": "inventory",
                        "target_id": inv.id,
                        "relation": "member_of",
                    }
                )

        # inventory → play
        for p in plays:
            if p.inventory_id is not None:
                edges.append(
                    {
                        "source_type": "inventory",
                        "source_id": p.inventory_id,
                        "target_type": "play",
                        "target_id": p.id,
                        "relation": "used_by_play",
                    }
                )

        # play → run
        for r in runs:
            if r.play_id is not None:
                edges.append(
                    {
                        "source_type": "play",
                        "source_id": r.play_id,
                        "target_type": "run",
                        "target_id": r.id,
                        "relation": "executed_as",
                    }
                )

        # Workflows, for those who may read them: each linked from the plays it runs.
        workflow_nodes: list[dict] = []
        if can_read_workflows(ctx):
            workflow_nodes, step_links, workflows_truncated = topology_workflows(db, limit)
            truncated = truncated or workflows_truncated
            edges.extend(
                {
                    "source_type": "play",
                    "source_id": play_id,
                    "target_type": "workflow",
                    "target_id": workflow_id,
                    "relation": "step_of",
                }
                for play_id, workflow_id in step_links
            )
            tag_workflow_runs(db, run_nodes)

        if truncated:
            # Cut nodes leave edges pointing at nothing: keep only edges between shown nodes.
            shown = (
                {("host", n["id"]) for n in host_nodes}
                | {("inventory", n["id"]) for n in inventory_nodes}
                | {("play", n["id"]) for n in play_nodes}
                | {("run", n["id"]) for n in run_nodes}
                | {("workflow", n["id"]) for n in workflow_nodes}
            )
            edges = [
                e
                for e in edges
                if (e["source_type"], e["source_id"]) in shown
                and (e["target_type"], e["target_id"]) in shown
            ]

        return {
            "data": {
                "nodes": {
                    "hosts": host_nodes,
                    "inventories": inventory_nodes,
                    "plays": play_nodes,
                    "runs": run_nodes,
                    "workflows": workflow_nodes,
                },
                "edges": edges,
                "truncated": truncated,
            }
        }
