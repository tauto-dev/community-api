"""
Public hook endpoints: inbound webhooks and the provisioning callback.

No JWT: a git host and a new machine have no Tauto session. A webhook
proves itself with its signature, a callback with the play's host config key
and its own address (tenant/services/inbound_webhooks.py,
tenant/services/provisioning_callback.py). Limited per client IP, bodies
capped at 1 MB, CSRF-exempt (no cookie session here).
"""

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from shared.cache.rate_limit_deps import create_abuse_limit
from shared.database.session import get_db_session
from shared.observability.logging import get_logger
from shared.security.namespace_names import is_valid_namespace_name
from shared.web.http import get_client_ip
from tenant.services.inbound_webhooks import MAX_BODY_BYTES, Outcome, handle_delivery
from tenant.services.provisioning_callback import handle_callback

logger = get_logger(__name__)
hooks_limit = create_abuse_limit("hooks", limit=120)

router = APIRouter(
    prefix="/hooks/v1/{namespace}", tags=["hooks"], dependencies=[Depends(hooks_limit)]
)


def _reply(outcome: Outcome) -> JSONResponse:
    body: dict = {"message": outcome.message}
    if outcome.run_name:
        body["run_name"] = outcome.run_name
    return JSONResponse(body, status_code=outcome.status_code)


async def _body(request: Request) -> bytes | None:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return None
    body = await request.body()
    return None if len(body) > MAX_BODY_BYTES else body


def _in_namespace(namespace: str, work):
    """Run *work(db)* in the namespace's database; 404 for one that can't exist."""
    if not is_valid_namespace_name(namespace):
        return Outcome(404, "Unknown webhook")
    try:
        for db in get_db_session(namespace):
            return work(db)
    except Exception:  # noqa: BLE001 -- an unknown namespace has no database
        logger.warning("hooks.namespace_unavailable", namespace=namespace)
        return Outcome(404, "Unknown webhook")
    return Outcome(404, "Unknown webhook")


@router.post("/callback/{play}")
async def provisioning_callback(namespace: str, play: str, request: Request):
    """A host asks for its own run of the play: ``host_config_key`` in a form or JSON body."""
    body = await _body(request)
    if body is None:
        return _reply(Outcome(413, "Body too large"))
    key = ""
    if request.headers.get("content-type", "").startswith("application/json"):
        try:
            import json

            key = str(json.loads(body or b"{}").get("host_config_key", ""))
        except (ValueError, AttributeError):
            key = ""
    else:
        key = str((await request.form()).get("host_config_key", ""))
    address = get_client_ip(request)
    return _reply(
        await run_in_threadpool(
            _in_namespace, namespace, lambda db: handle_callback(db, namespace, play, key, address)
        )
    )


@router.post("/{hook_id}")
async def inbound_webhook(namespace: str, hook_id: str, request: Request):
    """A git push delivery; it must be signed with the webhook's secret."""
    body = await _body(request)
    if body is None:
        return _reply(Outcome(413, "Body too large"))
    headers = {k.lower(): v for k, v in request.headers.items()}
    return _reply(
        await run_in_threadpool(
            _in_namespace,
            namespace,
            lambda db: handle_delivery(db, namespace, hook_id, headers, body),
        )
    )
