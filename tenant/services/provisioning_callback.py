"""Provisioning callback: a new machine asks for its own configuration run.

A play with a host config key accepts ``POST /hooks/v1/{namespace}/callback/{play}``
with that key. The caller's address (``request.client``, which uvicorn
resolves through ``FORWARDED_ALLOW_IPS`` only) must be one of the play's
inventory hosts: a static host's ``ip`` or ``hostname``, or a synced host's
``ansible_host``. Addresses compare as addresses (an IPv4-mapped IPv6 caller is
its IPv4); a DNS name is resolved, after the key check only, all names at once
within ``CALLBACK_DNS_TIMEOUT`` seconds and at most ``CALLBACK_DNS_MAX_NAMES``
of them. The run is limited to the matched hosts, and started by
``callback:<host>``; a second callback while that run is still going gets a 409.

# ponytail: no DNS cache, one lookup per name per callback; cache in Redis if
# inventories with thousands of names call back often.
"""

from __future__ import annotations

import hmac
import ipaddress
import re
import secrets
import socket
from concurrent.futures import ThreadPoolExecutor, wait

from cryptography.fernet import InvalidToken
from sqlalchemy.orm import Session

from shared.crypto.fernet import cipher_for_session
from shared.env import env_float, env_int
from shared.observability.logging import get_logger
from tenant.models.Play import Play
from tenant.models.Run import Run
from tenant.services.inbound_webhooks import Outcome

logger = get_logger(__name__)

DNS_TIMEOUT = env_float("CALLBACK_DNS_TIMEOUT", 3.0)
DNS_MAX_NAMES = env_int("CALLBACK_DNS_MAX_NAMES", 256)
_DNS_NAME = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9_](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?$")

Address = ipaddress.IPv4Address | ipaddress.IPv6Address


def enable(db: Session, play: Play) -> str:
    """Give the play a new key (returned once); an old key stops working."""
    key = secrets.token_urlsafe(32)
    play.host_config_key = cipher_for_session(db).encrypt(key.encode()).decode()
    db.commit()
    return key


def disable(db: Session, play: Play) -> None:
    play.host_config_key = ""
    db.commit()


def _address(value) -> Address | None:
    try:
        ip = ipaddress.ip_address(str(value or "").strip().strip("[]"))
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        return ip.ipv4_mapped
    return ip


def _resolve(name: str) -> set[Address]:
    try:
        infos = socket.getaddrinfo(name, None, proto=socket.IPPROTO_TCP)
    except OSError:  # unknown name, resolver down
        return set()
    return {a for a in (_address(info[4][0]) for info in infos) if a is not None}


def _resolved(names: list[str]) -> dict[str, set[Address]]:
    """Each name's addresses; a name not resolved in time has none."""
    if not names:
        return {}
    pool = ThreadPoolExecutor(max_workers=min(16, len(names)), thread_name_prefix="callback-dns")
    try:
        futures = {pool.submit(_resolve, name): name for name in names}
        done, late = wait(futures, timeout=DNS_TIMEOUT)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if late:
        logger.warning("callback.dns_unresolved", names=sorted(futures[f] for f in late)[:20])
    return {futures[f]: f.result() for f in done}


def matching_hosts(play: Play, address: str) -> list[str]:
    """Names of the play's inventory hosts at *address* (by address, or by DNS name)."""
    from tenant.services.inventory_snapshot import SnapshotError, parse_snapshot

    inventory = play.inventory
    caller = _address(address)
    if inventory is None or caller is None:
        return []
    # (host, what it is reached at): a literal address or a DNS name.
    targets = [(h.name, value) for h in inventory.hosts for value in (h.ip, h.hostname) if value]
    source = getattr(inventory, "source", None)
    if source is not None and source.snapshot:
        try:
            snapshot = parse_snapshot(source.snapshot)
        except SnapshotError:
            snapshot = None
        if snapshot is not None:
            targets += [
                (name, str(hostvars.get("ansible_host", name)))
                for name, hostvars in snapshot.hostvars.items()
            ]
    matched = {name for name, value in targets if _address(value) == caller}
    names = sorted(
        {
            value.rstrip(".").lower()
            for _, value in targets
            if _address(value) is None and _DNS_NAME.match(value.rstrip("."))
        }
    )
    if len(names) > DNS_MAX_NAMES:
        logger.warning("callback.dns_truncated", names=len(names), resolved=DNS_MAX_NAMES)
        names = names[:DNS_MAX_NAMES]
    addresses = _resolved(names)
    matched |= {
        name for name, value in targets if caller in addresses.get(value.rstrip(".").lower(), set())
    }
    return sorted(matched)


def handle_callback(db: Session, namespace: str, play_name: str, key: str, address: str) -> Outcome:
    play = db.query(Play).filter_by(name=play_name).first()
    stored = play.host_config_key if play else ""
    try:
        expected = cipher_for_session(db).decrypt(stored.encode()).decode() if stored else ""
    except InvalidToken:
        expected = ""
    # The same answer for an unknown play, a play without callback and a wrong key.
    if not play or not expected or not key or not hmac.compare_digest(key, expected):
        logger.warning("callback.refused", namespace=namespace, play=play_name, ip=address)
        return Outcome(403, "Unknown play or wrong host config key")
    if "limit" in (play.locked_launch_options or []):
        return Outcome(409, "This play locks its limit, so a host can't run it for itself")

    hosts = matching_hosts(play, address)
    if not hosts:
        logger.warning("callback.no_host", namespace=namespace, play=play_name, ip=address)
        return Outcome(400, f"No host of the play's inventory has the address {address}")
    starter = f"callback:{hosts[0]}"[:64]
    busy = (
        db.query(Run.id)
        .filter(
            Run.play_id == play.id,
            Run.runnedBy == starter,
            Run.status.in_(("pending", "running")),
        )
        .first()
    )
    if busy:
        return Outcome(409, "A run for this host is already going")

    from shared.env import fernet_secret_key
    from tenant.services.billing_gate import ensure_runs_allowed
    from tenant.services.job_naming import generate_job_name
    from tenant.services.playbook_runner import PlaybookRunner
    from tenant.services.run_events import record_run_event
    from tenant.services.run_overrides import RunOverrides

    ensure_runs_allowed(namespace)
    job_name = generate_job_name(play.name)
    result = PlaybookRunner().run(
        play,
        fernet_secret_key(),
        job_name,
        namespace,
        starter,
        launch=RunOverrides(limit=",".join(hosts)),
    )
    if not result.success and result.status_code >= 400:
        return Outcome(result.status_code, result.message, result.run_name or "")
    record_run_event(namespace, "started")
    logger.info("callback.started", namespace=namespace, play=play.name, hosts=hosts)
    return Outcome(202, "Run started", result.run_name or job_name)
