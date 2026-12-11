"""
Run notifications: tell webhooks, Slack and email that a run finished.

``notify_run_finished`` is called by the one writer that moves a run to a
terminal status (``persist_run_state``, the cancel path, or ``_persist_run``
for runs that fail before starting), so each run is announced once. Delivery
happens on a small thread pool and never blocks or fails the status write.

Webhook bodies are JSON signed with HMAC-SHA256 over ``"<timestamp>.<body>"``
(headers ``X-Tauto-Timestamp`` and ``X-Tauto-Signature: sha256=<hex>``), so a
receiver can check both origin and freshness. Every URL goes through
``shared.web.outbound``: public addresses only, connection pinned to the
address checked.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import httpx

from shared.database.session import session_scope
from shared.observability.logging import get_logger
from shared.web.http import frontend_url
from shared.web.outbound import public_transport
from tenant.services.run_launcher_notify import notify_launcher

logger = get_logger(__name__)

EVENTS = ("succeeded", "failed", "cancelled")
_ATTEMPTS = 3
_TIMEOUT = 10.0

_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="tauto-notify")


def _run_url(namespace: str, run_name: str) -> str:
    frontend = frontend_url()
    return f"{frontend}/core/{namespace}/runs/get/{run_name}"


def _drift_summary(report) -> dict:
    """A check run's drift, by host name only: task names stay on the run page."""
    return {
        "baseline_run": report.baseline_run,
        "drifted": report.drifted,
        "new": report.new,
        "resolved": report.resolved,
        "hosts": [h.host for h in report.hosts if h.changed > 0],
    }


def _drift_note(event: dict) -> str:
    drifted = (event.get("drift") or {}).get("drifted", 0)
    return f" · drift on {drifted} host{'s' if drifted != 1 else ''}" if drifted else ""


def build_event(namespace: str, run, drift=None) -> dict:
    """The JSON body sent to webhooks. Never carries variables or logs.

    *drift* is the run's ``DriftReport`` (check runs only), sent as a summary.
    """
    event = {
        "event": f"run.{run.status}",
        "namespace": namespace,
        "run": {
            "name": run.name,
            "status": run.status,
            "play": run.play.name if run.play else None,
            "requested_by": run.runnedBy,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "duration_seconds": run.duration_seconds,
            "termination_reason": run.termination_reason,
            "scm_revision": run.scm_revision or None,
            "url": _run_url(namespace, run.name),
        },
        "sent_at": datetime.now(UTC).isoformat(),
    }
    if drift is not None:
        event["drift"] = _drift_summary(drift)
    return event


def delivery_error(error: Exception) -> str:
    """Why a delivery failed, safe to log or show: never the URL.

    httpx errors embed the request URL in their message, and webhook/Slack URLs
    carry their token in the path or query.
    """
    from shared.web.outbound import UnsafeTarget

    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP {error.response.status_code}"
    if isinstance(error, httpx.TimeoutException):
        return "timed out"
    if isinstance(error, httpx.TransportError):
        return "could not connect"
    if isinstance(error, UnsafeTarget):
        return "URL resolves to a non-public address"
    if isinstance(error, RuntimeError) and "email" in str(error):
        return str(error)  # our own message, no URL
    return type(error).__name__


def sign(secret: str, timestamp: str, body: bytes) -> str:
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return f"sha256={digest.hexdigest()}"


def _slack_body(event: dict) -> dict:
    run = event["run"]
    reason = f" ({run['termination_reason']})" if run["termination_reason"] else ""
    return {
        "text": (
            f"Run *{run['status']}*{reason}: {run['play']} in {event['namespace']} "
            f"<{run['url']}|{run['name']}>{_drift_note(event)}"
        )
    }


async def _post(url: str, body: bytes, headers: dict[str, str]) -> None:
    async with httpx.AsyncClient(transport=public_transport(), timeout=_TIMEOUT) as client:
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                response = await client.post(url, content=body, headers=headers)
                if response.status_code < 500:
                    response.raise_for_status()
                    return
                error: Exception = httpx.HTTPStatusError(
                    f"HTTP {response.status_code}", request=response.request, response=response
                )
            except httpx.HTTPStatusError:
                raise  # 4xx: the receiver refused it, retrying won't help
            except Exception as e:  # noqa: BLE001 — network errors are retried
                error = e
            if attempt == _ATTEMPTS:
                raise error
            await asyncio.sleep(2**attempt)


def deliver(target, secrets: tuple[str, str], event: dict) -> None:
    """Send *event* to one target; raise when it could not be delivered."""
    url, secret = secrets
    if target.type == "email":
        from shared.email.service import render_template, send_email

        run = event["run"]
        html = render_template(
            "run_finished.html",
            {
                "status": run["status"],
                "play": run["play"],
                "namespace": event["namespace"],
                "run_name": run["name"],
                "run_url": run["url"],
                "reason": run["termination_reason"],
                "target": target.name,
            },
        )
        recipients = [e.strip() for e in target.emails.split(",") if e.strip()]
        subject = f"Run {run['status']}: {run['play']}{_drift_note(event)}"
        if not send_email(to=recipients, subject=subject, html=html):
            raise RuntimeError("email provider refused the message")
        return

    payload = _slack_body(event) if target.type == "slack" else event
    body = json.dumps(payload, separators=(",", ":")).encode()
    headers = {"Content-Type": "application/json", "User-Agent": "Tauto-Notifications"}
    if target.type == "webhook" and secret:
        timestamp = str(int(time.time()))
        headers["X-Tauto-Timestamp"] = timestamp
        headers["X-Tauto-Signature"] = sign(secret, timestamp, body)
    asyncio.run(_post(url, body, headers))


def decrypt_secrets(session, target) -> tuple[str, str]:
    """The target's (url, secret), decrypted with the session's namespace key."""
    from shared.crypto.fernet import cipher_for_session

    cipher = cipher_for_session(session)
    return tuple(  # type: ignore[return-value]
        cipher.decrypt(value.encode()).decode() if value else ""
        for value in (target.url, target.secret)
    )


def targets_for(session, run, events: set[str] | None = None) -> list:
    """Enabled targets that want one of the run's *events* and cover its play.

    *events* defaults to the run's outcome; a check run with drift adds
    ``drift``. A target wanting several of them still gets one delivery.
    """
    from tenant.models.NotificationTarget import NotificationTarget

    wanted = events or {run.status}
    matching = []
    for target in session.query(NotificationTarget).filter(NotificationTarget.enabled.is_(True)):
        if not wanted & set(target.events.split(",")):
            continue
        if target.plays and run.play_id not in {p.id for p in target.plays}:
            continue
        matching.append(target)
    return matching


def record_delivery(session, target_id: int, error: str | None) -> None:
    """Store the outcome of the latest delivery to a target, and commit it.

    A bulk UPDATE: the audit listener sees no change (this is not a user's),
    and two replicas finishing runs at once just leave the later outcome.
    """
    from tenant.models.NotificationTarget import NotificationTarget

    session.query(NotificationTarget).filter_by(id=target_id).update(
        {
            "last_status": "failed" if error else "sent",
            "last_error": (error or "")[:512],
            "last_attempt_at": datetime.now(UTC),
        },
        synchronize_session=False,
    )
    session.commit()


def _send_all(namespace: str, run_name: str) -> None:
    from tenant.models.Run import Run

    with session_scope(namespace) as session:
        run = session.query(Run).filter_by(name=run_name).first()
        # Inventory syncs are housekeeping: their outcome shows on the source.
        if run is None or run.kind != "play":
            return
        from tenant.services.drift import drift_report

        report = drift_report(session, run)
        events = {run.status} | ({"drift"} if report and report.drifted else set())
        event = build_event(namespace, run, report)
        for target in targets_for(session, run, events):
            target_id, target_name = target.id, target.name
            error = None
            try:
                deliver(target, decrypt_secrets(session, target), event)
                logger.info(
                    "notification.sent", namespace=namespace, run=run_name, target=target_name
                )
            except Exception as e:  # noqa: BLE001 — one bad target must not stop the others
                error = delivery_error(e)
                logger.warning(
                    "notification.failed",
                    namespace=namespace,
                    run=run_name,
                    target=target_name,
                    error=error,
                )
            record_delivery(session, target_id, error)
        notify_launcher(session, run, event)


def _send_all_logged(namespace: str, run_name: str) -> None:
    """Executor task. Nobody reads its future, so a failure outside the
    per-target loop (session, event, target lookup) is logged here or lost."""
    try:
        _send_all(namespace, run_name)
    except Exception:
        logger.exception("notification.dispatch_failed", namespace=namespace, run=run_name)


def build_approval_event(namespace: str, run_name: str, workflow: str, step: str) -> dict:
    return {
        "event": "approval.pending",
        "namespace": namespace,
        "approval": {
            "workflow": workflow,
            "workflow_run": run_name,
            "step": step,
            "url": f"{frontend_url()}/core/{namespace}/workflow-runs/get/{run_name}",
        },
        "sent_at": datetime.now(UTC).isoformat(),
    }


def _deliver_approval(target, secrets: tuple[str, str], event: dict) -> None:
    info = event["approval"]
    if target.type == "email":
        from shared.email.service import render_template, send_email

        html = render_template(
            "approval_pending.html",
            {
                "workflow": info["workflow"],
                "step": info["step"],
                "namespace": event["namespace"],
                "run_name": info["workflow_run"],
                "run_url": info["url"],
                "target": target.name,
            },
        )
        recipients = [e.strip() for e in target.emails.split(",") if e.strip()]
        if not send_email(to=recipients, subject=f"Approval needed: {info['workflow']}", html=html):
            raise RuntimeError("email provider refused the message")
        return
    slack_text = (
        f"Approval needed: *{info['step']}* in {info['workflow']} "
        f"({event['namespace']}) <{info['url']}|{info['workflow_run']}>"
    )
    _post_event(target, secrets, event, slack_text)


def _post_event(target, secrets: tuple[str, str], event: dict, slack_text: str) -> None:
    """Send *event* to a webhook (signed) or *slack_text* to a Slack target."""
    url, secret = secrets
    payload = {"text": slack_text} if target.type == "slack" else event
    body = json.dumps(payload, separators=(",", ":")).encode()
    headers = {"Content-Type": "application/json", "User-Agent": "Tauto-Notifications"}
    if target.type == "webhook" and secret:
        timestamp = str(int(time.time()))
        headers["X-Tauto-Timestamp"] = timestamp
        headers["X-Tauto-Signature"] = sign(secret, timestamp, body)
    asyncio.run(_post(url, body, headers))


def _send_to(namespace: str, wanted: str, event: dict, deliver, label: str) -> None:
    """Deliver *event* to every enabled target that lists the *wanted* event."""
    from tenant.models.NotificationTarget import NotificationTarget

    with session_scope(namespace) as session:
        targets = [
            t
            for t in session.query(NotificationTarget).filter(NotificationTarget.enabled.is_(True))
            if wanted in t.events.split(",")
        ]
        for target in targets:
            target_id, target_name = target.id, target.name
            error = None
            try:
                deliver(target, decrypt_secrets(session, target), event)
                logger.info("notification.sent", namespace=namespace, run=label, target=target_name)
            except Exception as e:  # noqa: BLE001 — one bad target must not stop the others
                error = delivery_error(e)
                logger.warning(
                    "notification.failed",
                    namespace=namespace,
                    run=label,
                    target=target_name,
                    error=error,
                )
            record_delivery(session, target_id, error)


def _send_approval(namespace: str, run_name: str, workflow: str, step: str) -> None:
    event = build_approval_event(namespace, run_name, workflow, step)
    _send_to(namespace, "approval_pending", event, _deliver_approval, run_name)


def _send_approval_logged(*args) -> None:
    try:
        _send_approval(*args)
    except Exception:
        logger.exception("notification.dispatch_failed", run=args[1])


def notify_approval_pending(namespace: str, run_name: str, workflow: str, step: str) -> None:
    """Queue the notifications for a workflow step that waits for an approval."""
    try:
        _executor.submit(_send_approval_logged, namespace, run_name, workflow, step)
    except RuntimeError:
        logger.warning("notification.skipped_shutdown", namespace=namespace, run=run_name)


def build_launch_failed_event(
    namespace: str, kind: str, name: str, message: str, path: str
) -> dict:
    return {
        "event": "launch.failed",
        "namespace": namespace,
        "launch": {
            "kind": kind,
            "name": name,
            "message": message,
            "url": f"{frontend_url()}/core/{namespace}{path}",
        },
        "sent_at": datetime.now(UTC).isoformat(),
    }


def _deliver_launch_failed(target, secrets: tuple[str, str], event: dict) -> None:
    info = event["launch"]
    if target.type == "email":
        from shared.email.service import render_template, send_email

        html = render_template(
            "launch_failed.html",
            {
                "kind": info["kind"],
                "name": info["name"],
                "message": info["message"],
                "namespace": event["namespace"],
                "url": info["url"],
                "target": target.name,
            },
        )
        recipients = [e.strip() for e in target.emails.split(",") if e.strip()]
        if not send_email(to=recipients, subject=f"Could not start: {info['name']}", html=html):
            raise RuntimeError("email provider refused the message")
        return
    slack_text = (
        f"Could not start the {info['kind']} *{info['name']}* ({event['namespace']}): "
        f"{info['message']} <{info['url']}|Open>"
    )
    _post_event(target, secrets, event, slack_text)


def _send_launch_failed(namespace: str, kind: str, name: str, message: str, path: str) -> None:
    event = build_launch_failed_event(namespace, kind, name, message, path)
    _send_to(namespace, "failed", event, _deliver_launch_failed, name)


def _send_launch_failed_logged(*args) -> None:
    try:
        _send_launch_failed(*args)
    except Exception:
        logger.exception("notification.dispatch_failed", run=args[2])


def notify_launch_failed(namespace: str, kind: str, name: str, message: str, path: str) -> None:
    """Queue the "failed" notifications for an unattended launch (a schedule, a
    workflow step) that could not start. It created no run, so no ``run.failed``
    goes out for it. *path* is the page to open, below ``/core/{namespace}``."""
    try:
        _executor.submit(_send_launch_failed_logged, namespace, kind, name, message, path)
    except RuntimeError:
        logger.warning("notification.skipped_shutdown", namespace=namespace, run=name)


def notify_run_finished(namespace: str, run_name: str) -> None:
    """Queue the notifications for a run that just reached a terminal status."""
    try:
        _executor.submit(_send_all_logged, namespace, run_name)
    except RuntimeError:  # executor shut down (process stopping)
        logger.warning("notification.skipped_shutdown", namespace=namespace, run=run_name)


def shutdown(wait: bool = False) -> None:
    _executor.shutdown(wait=wait, cancel_futures=not wait)
