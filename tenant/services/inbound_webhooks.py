"""Inbound webhooks: a signed push starts a play or a workflow.

Providers: GitHub, GitLab, Bitbucket (Cloud and Data Center) and ``generic``
(any sender). A delivery is checked in this order, and each failure stops it:

1. the webhook exists and is enabled (404 otherwise, the same for both: an
   unknown id and a disabled hook look alike);
2. the signature, compared in constant time (401): an HMAC-SHA256 of the raw
   body with the secret in GitHub's ``X-Hub-Signature-256``, Bitbucket's
   ``X-Hub-Signature`` or generic's ``X-Tauto-Signature`` (``sha256=<hex>``);
   the secret itself in GitLab's ``X-Gitlab-Token`` or generic's
   ``X-Tauto-Token`` (for senders that can't compute an HMAC);
3. the event: a ping answers 200; anything but a push is ignored (202);
4. the delivery id was not seen in the last week (200, nothing started);
5. a pushed branch, not deleted, matches the webhook's glob (202, nothing
   started). A Bitbucket push can carry several branches: the first match wins.

The run gets ``tauto_webhook_{provider,event,ref,branch,sha,repository}`` as
extra vars (a play that locks extra vars gets none), never the whole payload,
and checks out the pushed commit when the push is to the play's own project
repository (``same_repository``); otherwise it runs the project's branch. A
workflow keeps the push and hands both to each step. Runs are started by
``webhook:<name>``.

Generic body: ``{"branch": "main", "commit": "<sha>", "repository": "<git URL>"}``,
every field optional; the delivery id goes in ``X-Tauto-Delivery``.
"""

from __future__ import annotations

import fnmatch
import hashlib
import hmac
import json
import re
import secrets
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

import yaml
from cryptography.fernet import InvalidToken
from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shared.crypto.fernet import cipher_for_session
from shared.observability.logging import get_logger
from tenant.models.InboundWebhook import InboundWebhook, WebhookDelivery
from tenant.models.Play import Play
from tenant.models.Workflow import Workflow
from tenant.services.run_overrides import PushOverrides, RunOverrides

logger = get_logger(__name__)

MAX_BODY_BYTES = 1024 * 1024
DELIVERY_MEMORY = timedelta(days=7)


@dataclass
class Outcome:
    status_code: int
    message: str
    run_name: str = ""


# ── Management ─────────────────────────────────────────────────────


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def seal(db: Session, secret: str) -> str:
    return cipher_for_session(db).encrypt(secret.encode()).decode()


def _target(db: Session, play: str | None, workflow: str | None) -> tuple[int | None, int | None]:
    if bool(play) == bool(workflow):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A webhook starts either a play or a workflow",
        )
    id_column = Play.id if play else Workflow.id
    row_id: int | None = db.query(id_column).filter_by(name=play or workflow).scalar()
    if row_id is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{'Play' if play else 'Workflow'} '{play or workflow}' not found",
        )
    return (row_id, None) if play else (None, row_id)


def get_webhook(db: Session, name: str) -> InboundWebhook:
    hook = db.query(InboundWebhook).filter_by(name=name).first()
    if hook is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found")
    return hook


def save_webhook(
    db: Session, body, user: str, current: str | None = None
) -> tuple[InboundWebhook, str]:
    """Create (with a new secret, returned once) or update a webhook."""
    play_id, workflow_id = _target(db, body.play, body.workflow)
    secret = ""
    if current is None:
        secret = new_secret()
        hook = InboundWebhook(
            name=body.name,
            hook_id=secrets.token_hex(16),
            provider=body.provider,
            secret=seal(db, secret),
            createdBy=user,
        )
        db.add(hook)
    else:
        hook = get_webhook(db, current)
        hook.name = body.name
        hook.provider = body.provider
        hook.updatedBy = user
    hook.play_id, hook.workflow_id = play_id, workflow_id
    hook.branch = body.branch
    hook.enabled = body.enabled
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="A webhook with that name already exists"
        ) from exc
    return hook, secret


def rotate_secret(db: Session, name: str, user: str) -> str:
    hook = get_webhook(db, name)
    secret = new_secret()
    hook.secret = seal(db, secret)
    hook.updatedBy = user
    db.commit()
    return secret


def webhook_out(db: Session, hook: InboundWebhook, origin: str, namespace: str) -> dict:
    play = db.get(Play, hook.play_id) if hook.play_id else None
    workflow = db.get(Workflow, hook.workflow_id) if hook.workflow_id else None
    return {
        "name": hook.name,
        "provider": hook.provider,
        "play": play.name if play else None,
        "workflow": workflow.name if workflow else None,
        "branch": hook.branch,
        "enabled": hook.enabled,
        "url": f"{origin}/hooks/v1/{namespace}/{hook.hook_id}",
        "last_delivery_at": hook.last_delivery_at,
        "last_status": hook.last_status,
        "last_error": hook.last_error,
    }


# ── Deliveries ─────────────────────────────────────────────────────

ZERO_SHA = re.compile(r"^0+$")


@dataclass(frozen=True)
class Push:
    """One pushed branch, whatever the provider."""

    provider: str
    ref: str = ""
    sha: str = ""
    repository: str = ""  # "owner/name" as the provider shows it
    repo_urls: tuple[str, ...] = ()
    deleted: bool = False

    @property
    def branch(self) -> str:
        return self.ref.removeprefix("refs/heads/") if self.ref.startswith("refs/heads/") else ""

    def vars(self) -> dict[str, str]:
        return {
            "tauto_webhook_provider": self.provider,
            "tauto_webhook_event": "push",
            "tauto_webhook_ref": self.ref,
            "tauto_webhook_branch": self.branch,
            "tauto_webhook_sha": self.sha,
            "tauto_webhook_repository": self.repository,
        }

    def to_dict(self) -> dict:
        return {**asdict(self), "repo_urls": list(self.repo_urls)}

    @classmethod
    def from_dict(cls, data: dict) -> Push:
        fields = {
            k: data[k] for k in ("provider", "ref", "sha", "repository", "deleted") if k in data
        }
        return cls(**fields, repo_urls=tuple(data.get("repo_urls") or ()))


def _text(value, limit: int = 255) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _sha(value) -> str:
    """A commit id, lowercased; "" for anything else (never reaches the clone)."""
    sha = _text(value, 64).lower()
    return sha if re.fullmatch(r"[0-9a-f]{7,64}", sha) else ""


def _push(provider, ref, sha, repository, urls, deleted=False) -> Push:
    raw_sha = _text(sha, 64)
    return Push(
        provider=provider,
        ref=_text(ref),
        sha=_sha(raw_sha),
        repository=_text(repository),
        repo_urls=tuple(u for u in (_text(u, 512) for u in urls) if u),
        deleted=deleted or bool(raw_sha and ZERO_SHA.match(raw_sha)),
    )


def _get(data, *path):
    for key in path:
        data = data.get(key) if isinstance(data, dict) else None
    return data


def parse_push(provider: str, payload: dict) -> list[Push]:
    """The pushed branches of a delivery; only these fields ever reach a run."""
    if provider == "github":
        repo = payload.get("repository") or {}
        urls = [_get(repo, k) for k in ("clone_url", "ssh_url", "html_url")]
        return [
            _push(
                provider,
                payload.get("ref"),
                payload.get("after"),
                _get(repo, "full_name"),
                urls,
                deleted=payload.get("deleted") is True,
            )
        ]
    if provider == "gitlab":
        project = payload.get("project") or {}
        urls = [_get(project, k) for k in ("git_http_url", "git_ssh_url", "web_url")]
        # A deleted branch: no checkout_sha, and "after" is all zeros.
        sha = payload.get("checkout_sha") or payload.get("after")
        return [
            _push(provider, payload.get("ref"), sha, _get(project, "path_with_namespace"), urls)
        ]
    if provider == "bitbucket":
        return _bitbucket_pushes(payload)
    # generic: {"branch", "commit", "repository"}, all optional.
    branch = _text(payload.get("branch"))
    repository = _text(payload.get("repository"), 512)
    return [
        _push(
            provider,
            f"refs/heads/{branch}" if branch else "",
            payload.get("commit"),
            repository,
            [repository] if "://" in repository or "@" in repository else [],
        )
    ]


def _bitbucket_pushes(payload: dict) -> list[Push]:
    repo = payload.get("repository") or {}
    changes = _get(payload, "push", "changes")
    if isinstance(changes, list):  # Cloud: repo:push
        urls = [_get(repo, "links", "html", "href")]
        pushes = []
        for change in changes:
            if not isinstance(change, dict):
                continue
            new, old = change.get("new"), change.get("old")
            target = new if isinstance(new, dict) else old
            if not isinstance(target, dict) or target.get("type") != "branch":
                continue
            # A deleted branch has no "new" (and is "closed").
            deleted = not isinstance(new, dict) or change.get("closed") is True
            pushes.append(
                _push(
                    "bitbucket",
                    f"refs/heads/{_text(target.get('name'))}",
                    "" if deleted else _get(target, "target", "hash"),
                    _get(repo, "full_name"),
                    urls,
                    deleted=deleted,
                )
            )
        return pushes
    # Data Center: repo:refs_changed. Its repository may have no links: then
    # "KEY/slug" is matched against the project's URL path.
    clone = _get(repo, "links", "clone")
    urls = [c.get("href") for c in clone if isinstance(c, dict)] if isinstance(clone, list) else []
    key, slug = _text(_get(repo, "project", "key")), _text(repo.get("slug"))
    pushes = []
    for change in payload.get("changes") or []:
        if not isinstance(change, dict):
            continue
        ref = _text(_get(change, "ref", "id")) or _text(change.get("refId"))
        if not ref.startswith("refs/heads/"):
            continue
        pushes.append(
            _push(
                "bitbucket",
                ref,
                change.get("toHash"),
                f"{key}/{slug}" if key and slug else "",
                urls,
                deleted=change.get("type") == "DELETE",
            )
        )
    return pushes


def _repo_key(url: str) -> str:
    """host/path of a git URL, lowercased, without scheme, user, port, ".git" or "/scm"."""
    url = url.strip()
    if "://" not in url and re.match(r"^[^/@]+@[^/:]+:", url):  # git@host:owner/repo
        user_host, path = url.split(":", 1)
        url = f"ssh://{user_host}/{path}"
    parsed = urlparse(url if "://" in url else f"https://{url}")
    path = parsed.path.strip("/").removesuffix(".git").removeprefix("scm/")
    return f"{(parsed.hostname or '').lower()}/{path.lower()}"


def same_repository(project_url: str, push: Push) -> bool:
    """Whether *push* is to the play's project (only then is its commit run)."""
    if not project_url:
        return False
    project = _repo_key(project_url)
    if push.repo_urls:
        return any(_repo_key(url) == project for url in push.repo_urls)
    name = push.repository.strip("/").lower()
    return bool(name) and "/" in name and project.endswith("/" + name)


def push_launch(play, push: Push, base: RunOverrides | None = None) -> RunOverrides | None:
    """*base* (a workflow step's own launch) plus the push: its details as extra
    vars, unless the play locks them, and its commit if it is the play's repository.
    """
    from tenant.services.vars_yaml import parse_vars_yaml

    launch = PushOverrides.model_validate(base.model_dump() if base else {})
    if "extra_vars" not in (play.locked_launch_options or []):
        own = parse_vars_yaml(launch.extra_vars) if launch.extra_vars.strip() else {}
        launch.extra_vars = yaml.safe_dump({**push.vars(), **own}, sort_keys=True)
    project = getattr(play, "project", None)
    if push.sha and project is not None and same_repository(project.url, push):
        launch.git_branch, launch.git_commit = push.branch or None, push.sha
    if launch == PushOverrides():
        return base
    return launch


def signature_ok(provider: str, secret: str, headers, body: bytes) -> bool:
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if provider == "github":
        sent = headers.get("x-hub-signature-256", "")
    elif provider == "bitbucket":
        sent = headers.get("x-hub-signature", "")
    elif provider == "generic":
        sent = headers.get("x-tauto-signature", "")
        token = headers.get("x-tauto-token", "")
        if not sent and token:  # for senders that can't compute an HMAC
            return hmac.compare_digest(token, secret)
    else:
        sent, expected = headers.get("x-gitlab-token", ""), secret
    return bool(sent) and hmac.compare_digest(sent, expected)


def _event(provider: str, headers) -> tuple[str, str]:
    """(event: "ping" | "push" | other, delivery id)."""
    if provider == "github":
        return headers.get("x-github-event", ""), headers.get("x-github-delivery", "")
    if provider == "bitbucket":
        event = headers.get("x-event-key", "")
        delivery = headers.get("x-request-uuid", "") or headers.get("x-request-id", "")
        if event in ("repo:push", "repo:refs_changed"):
            event = "push"
        elif event == "diagnostics:ping":
            event = "ping"
        return event, delivery
    if provider == "generic":
        return "push", headers.get("x-tauto-delivery", "")
    event = headers.get("x-gitlab-event", "")
    delivery = headers.get("x-gitlab-event-uuid", "") or headers.get("idempotency-key", "")
    return ("push" if event == "Push Hook" else event), delivery


def _remember(db: Session, hook: InboundWebhook, delivery_id: str) -> bool:
    """Record the delivery id; False when it was already seen (a replay)."""
    if not delivery_id:
        return True  # nothing to dedup on; the signature still guards it
    db.query(WebhookDelivery).filter(
        WebhookDelivery.webhook_id == hook.id,
        WebhookDelivery.received_at < datetime.now(UTC) - DELIVERY_MEMORY,
    ).delete(synchronize_session=False)
    db.add(WebhookDelivery(webhook_id=hook.id, delivery_id=delivery_id[:128]))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return False
    return True


def _start(db: Session, namespace: str, hook: InboundWebhook, push: Push) -> Outcome:
    from tenant.services.billing_gate import ensure_runs_allowed

    ensure_runs_allowed(namespace)
    starter = f"webhook:{hook.name}"[:64]
    if hook.workflow_id:
        from tenant.services.workflow_engine import start_workflow

        workflow = db.get(Workflow, hook.workflow_id)
        if workflow is None:
            return Outcome(404, "The workflow no longer exists")
        run = start_workflow(db, namespace, workflow, starter, push=push)
        return Outcome(202, "Workflow started", run.name)

    from shared.env import fernet_secret_key
    from tenant.services.job_naming import generate_job_name
    from tenant.services.playbook_runner import PlaybookRunner
    from tenant.services.run_events import record_run_event

    play = db.get(Play, hook.play_id) if hook.play_id else None
    if play is None:
        return Outcome(404, "The play no longer exists")
    launch = push_launch(play, push)
    job_name = generate_job_name(play.name)
    result = PlaybookRunner().run(
        play, fernet_secret_key(), job_name, namespace, starter, launch=launch
    )
    if not result.success and result.status_code >= 400:
        return Outcome(result.status_code, result.message, result.run_name or "")
    record_run_event(namespace, "started")
    pinned = isinstance(launch, PushOverrides) and launch.git_commit
    message = "Run started" if pinned else "Run started on the project's branch"
    return Outcome(202, message, result.run_name or job_name)


def _record(db: Session, hook: InboundWebhook, outcome: Outcome) -> None:
    db.query(InboundWebhook).filter_by(id=hook.id).update(
        {
            "last_delivery_at": datetime.now(UTC),
            "last_status": str(outcome.status_code),
            "last_error": "" if outcome.status_code < 400 else outcome.message[:512],
        },
        synchronize_session=False,
    )
    db.commit()


def handle_delivery(db: Session, namespace: str, hook_id: str, headers, body: bytes) -> Outcome:
    hook = db.query(InboundWebhook).filter_by(hook_id=hook_id).first()
    if hook is None or not hook.enabled:
        return Outcome(404, "Unknown webhook")
    try:
        secret = cipher_for_session(db).decrypt(hook.secret.encode()).decode()
    except InvalidToken:
        logger.error("webhook.secret_unreadable", namespace=namespace, webhook=hook.name)
        return Outcome(500, "Webhook secret unreadable; rotate it")
    if not signature_ok(hook.provider, secret, headers, body):
        logger.warning("webhook.bad_signature", namespace=namespace, webhook=hook.name)
        outcome = Outcome(401, "Bad signature")
        _record(db, hook, outcome)
        return outcome

    event, delivery_id = _event(hook.provider, headers)
    if event == "ping":
        return Outcome(200, "pong")
    if event != "push":
        return Outcome(202, f"Ignored event: {event or 'unknown'}"[:128])
    if not _remember(db, hook, delivery_id):
        return Outcome(200, "Delivery already handled")
    try:
        payload = json.loads(body or b"{}")
        if not isinstance(payload, dict):
            raise ValueError("not an object")
    except ValueError:
        outcome = Outcome(400, "The body is not a JSON object")
        _record(db, hook, outcome)
        return outcome

    pushes = parse_push(hook.provider, payload)
    live = [p for p in pushes if not p.deleted]
    glob = hook.branch or "*"
    # A generic push may name no branch: only "*" accepts it.
    push = next(
        (
            p
            for p in live
            if (p.branch or p.provider == "generic") and fnmatch.fnmatchcase(p.branch, glob)
        ),
        None,
    )
    if push is None:
        if pushes and not live:
            outcome = Outcome(202, "Branch deleted, nothing to run")
        else:
            shown = ", ".join(p.branch or p.ref for p in live) or "none"
            outcome = Outcome(202, f"Branch {shown!r} doesn't match"[:256])
        _record(db, hook, outcome)
        return outcome

    try:
        outcome = _start(db, namespace, hook, push)
    except HTTPException as e:  # billing gate
        outcome = Outcome(e.status_code, str(e.detail))
    logger.info(
        "webhook.delivered",
        namespace=namespace,
        webhook=hook.name,
        status=outcome.status_code,
        run=outcome.run_name or None,
    )
    _record(db, hook, outcome)
    return outcome
