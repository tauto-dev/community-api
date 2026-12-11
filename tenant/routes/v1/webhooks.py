"""
Managing inbound webhooks and a play's provisioning callback.

Both decide when a play runs, so they need the ``plays`` permission
(``webhooks`` is an alias of it, tenant/utils/auth_permissions.py).
"""

from fastapi import APIRouter, HTTPException, Request, status

from shared.database.session import get_db_session
from shared.web.http import get_external_origin
from shared.web.schemas import DataResponse, MessageResponse
from tenant.models.InboundWebhook import InboundWebhook
from tenant.models.Play import Play
from tenant.schemas.webhooks import CallbackOut, SecretOut, WebhookCreated, WebhookIn, WebhookOut
from tenant.services import audit
from tenant.services import inbound_webhooks as hooks
from tenant.services import provisioning_callback as callback
from tenant.utils.auth_context import NamespaceAuth

router = APIRouter(prefix="/api/v1/webhooks", tags=["webhooks"])
callback_router = APIRouter(prefix="/api/v1/plays", tags=["plays"])


def _play(db, name: str) -> Play:
    play = db.query(Play).filter_by(name=name).first()
    if play is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Play not found")
    return play


def _origin(request: Request) -> str:
    return get_external_origin(request, "TENANT_EXTERNAL_URL")


@router.get("", response_model=DataResponse[list[WebhookOut]])
def list_webhooks(
    request: Request, ctx: NamespaceAuth, play: str | None = None, workflow: str | None = None
):
    from tenant.models.Workflow import Workflow

    for db in get_db_session(ctx.namespace):
        query = db.query(InboundWebhook).order_by(InboundWebhook.name)
        if play:
            query = query.join(Play, Play.id == InboundWebhook.play_id).filter(Play.name == play)
        if workflow:
            query = query.join(Workflow, Workflow.id == InboundWebhook.workflow_id).filter(
                Workflow.name == workflow
            )
        origin = _origin(request)
        return {"data": [hooks.webhook_out(db, h, origin, ctx.namespace) for h in query.all()]}


@router.post("", response_model=DataResponse[WebhookCreated], status_code=status.HTTP_201_CREATED)
def create_webhook(request: Request, body: WebhookIn, ctx: NamespaceAuth):
    for db in get_db_session(ctx.namespace):
        hook, secret = hooks.save_webhook(db, body, ctx.user.name or "")
        shown = hooks.webhook_out(db, hook, _origin(request), ctx.namespace)
        return {"data": {**shown, "secret": secret}}


@router.post("/{name}", response_model=DataResponse[WebhookOut])
def update_webhook(request: Request, name: str, body: WebhookIn, ctx: NamespaceAuth):
    for db in get_db_session(ctx.namespace):
        hook, _ = hooks.save_webhook(db, body, ctx.user.name or "", current=name)
        return {"data": hooks.webhook_out(db, hook, _origin(request), ctx.namespace)}


@router.post("/{name}/rotate", response_model=SecretOut)
def rotate_webhook_secret(name: str, ctx: NamespaceAuth):
    """A new secret, shown once; the old one stops working now."""
    for db in get_db_session(ctx.namespace):
        secret = hooks.rotate_secret(db, name, ctx.user.name or "")
        audit.record(db, "rotate", "webhooks", name)
        db.commit()
        return {"secret": secret}


@router.delete("/{name}", response_model=MessageResponse)
def delete_webhook(name: str, ctx: NamespaceAuth):
    for db in get_db_session(ctx.namespace):
        db.delete(hooks.get_webhook(db, name))
        db.commit()
        return {"message": "Webhook deleted"}


@callback_router.post("/{name}/callback", response_model=CallbackOut)
def enable_callback(request: Request, name: str, ctx: NamespaceAuth):
    """Turn on (or re-key) the play's provisioning callback; the key is shown once."""
    for db in get_db_session(ctx.namespace):
        play = _play(db, name)
        key = callback.enable(db, play)
        audit.record(db, "rotate", "plays", f"{name}/callback")
        db.commit()
        url = f"{_origin(request)}/hooks/v1/{ctx.namespace}/callback/{play.name}"
        return {"url": url, "host_config_key": key}


@callback_router.delete("/{name}/callback", response_model=MessageResponse)
def disable_callback(name: str, ctx: NamespaceAuth):
    for db in get_db_session(ctx.namespace):
        callback.disable(db, _play(db, name))
        audit.record(db, "delete", "plays", f"{name}/callback")
        db.commit()
        return {"message": "Callback turned off"}
