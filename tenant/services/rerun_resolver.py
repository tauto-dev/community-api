"""Rerun resolution.

Rebuilds the execution inputs of a past run from the provenance snapshots
captured when that run was launched (``RunResourceSnapshot``), so that
re-running reproduces the original run instead of silently picking up
whatever the play's resources look like *now*.

What gets pinned, and what deliberately does not:

* **Pinned** — every non-secret field of the play, project, inventory and
  hosts, replayed verbatim from the snapshot (host IP, git branch, tags,
  forks, group/host vars...). These are what the run *targets*.
* **Pinned identity, live value** — credentials and the connected network.
  The *row* the original run used is pinned by ``resource_id``, so a play
  that has since been re-pointed at a different credential still reruns
  with the original one. But the secret material itself is read from that
  row's current state.

The second point is intentional. Secrets are masked in every snapshot
(``resource_versioning._snapshot_resource``), so the historical value does
not exist to replay — and replaying it would be wrong anyway: a rotated
password no longer opens the target host, and a connected network's real
per-run credential is ephemeral, minted at launch and revoked on
completion (``tenant/services/vpn/base.py``). Pinning *what you target*
aids reproducibility; pinning *how you authenticate* just fails.

The objects returned here are plain attribute bags, not ORM instances.
Everything downstream of ``PlaybookRunner.run()`` reads the play by
attribute access only, so a look-alike stands in safely and, importantly,
without any risk of writing snapshot values back to the live tables.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from shared.models.KubernetesCluster import TenantKubernetesCluster
from shared.observability.logging import get_logger
from tenant.models.ConnectedNetwork import ConnectedNetwork
from tenant.models.Credential import Credential
from tenant.models.Inventory import Inventory
from tenant.models.Run import Run
from tenant.models.RunResourceSnapshot import RunResourceSnapshot

logger = get_logger(__name__)

# Resource types replayed verbatim from the original run's snapshot.
# Credentials and connected-networks are excluded on purpose (see module
# docstring): their identity is pinned but their value is read live.
PINNED_RESOURCE_TYPES = ("plays", "projects", "inventories", "hosts")

# Fallbacks used only when a snapshot is missing the key entirely (an
# incomplete or malformed provenance record). Every key a snapshot *does*
# carry is replayed as-is — see _exec_view.
_PLAY_DEFAULTS = {
    "name": "",
    "environment": "",
    "verbosity": 0,
    "check_mode": False,
    "diff_mode": False,
    "tags": "",
    "skip_tags": "",
    "limit": "",
    "forks": 5,
    "become": False,
    "connection_timeout": 30,
    "run_on": "auto",
    "ansible_version": "",
}
_PROJECT_DEFAULTS = {"name": "", "url": "", "branch": "", "path": ""}
_INVENTORY_DEFAULTS = {"name": "", "environment": "", "groups": ""}
_HOST_DEFAULTS = {"name": "", "hostname": "", "ip": "", "environment": ""}


def _vault_credentials_for(play_snapshot: dict, credential_for) -> list[Credential]:
    """The play's vault credentials, from a snapshot of either shape: a list of
    names (``vault_credentials``) or, before plays took several, one name."""
    names = play_snapshot.get("vault_credentials")
    if names is None:
        names = [play_snapshot["vault_credential"]] if play_snapshot.get("vault_credential") else []
    owner = f"play '{play_snapshot.get('name', '?')}'"
    found = (credential_for({"credential": name}, owner) for name in names)
    return [credential for credential in found if credential is not None]


def _exec_view(defaults: dict, snapshot: dict, **relationships: Any) -> SimpleNamespace:
    """Build a resource look-alike from a snapshot.

    Every scalar the snapshot recorded is carried over verbatim, rather than
    being copied field by field. That matters for staying correct over time: a
    new column added to Play/Host/Project is captured by ``_snapshot_resource``
    automatically, so it flows through to reruns here without anyone having to
    remember to extend this module. A hardcoded field list would instead fall
    back to the runner's ``getattr(play, x, default)`` and silently execute a
    rerun with default settings.

    ``relationships`` are applied last because the snapshot stores those as
    plain names (``inventory: "prod"``), which execution cannot use — they have
    to be replaced by the real objects.
    """
    return SimpleNamespace(**{**defaults, **snapshot, **relationships})


@dataclass
class RerunResolution:
    """Everything a rerun needs that differs from a fresh launch."""

    # Play look-alike carrying the pinned field values, with live
    # Credential / ConnectedNetwork rows attached.
    exec_play: Any
    # The original run's snapshot rows for PINNED_RESOURCE_TYPES, copied
    # forward onto the new run so its provenance reports the same revisions.
    pinned_snapshots: list[RunResourceSnapshot] = field(default_factory=list)
    # Live rows actually used; re-snapshotted at their *current* revision so
    # the new run's provenance does not claim a revision it never used.
    live_credentials: list[Credential] = field(default_factory=list)
    live_network: ConnectedNetwork | None = None


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def _load_snapshot(row: RunResourceSnapshot) -> dict:
    """Decode one snapshot row's JSON payload, tolerating malformed rows."""
    try:
        data = json.loads(row.snapshot) if row.snapshot else {}
    except json.JSONDecodeError:
        logger.warning(
            "run.rerun.snapshot_decode_failed",
            resource_type=row.resource_type,
            resource_name=row.resource_name,
        )
        return {}
    return data if isinstance(data, dict) else {}


def _resolve_credential(
    session: Session,
    name: str | None,
    credential_rows: dict[str, RunResourceSnapshot],
    owner: str,
) -> Credential | None:
    """Resolve a credential by the identity the original run recorded.

    ``name`` comes from the owning resource's snapshot: ``_snapshot_resource``
    drops the raw ``credential_id`` column and stores the relationship *name*
    instead, so the row id has to come from the run's own ``credentials``
    snapshot rows. Both sides were captured in the same instant, so a later
    rename cannot break the match.
    """
    if not name:
        return None

    row = credential_rows.get(name)
    if row is None or row.resource_id is None:
        # The run recorded a credential on this resource but no matching
        # credentials snapshot row — provenance is incomplete, and guessing
        # from the live binding would defeat the point of pinning.
        raise _conflict(
            f"Cannot rerun: the original run used credential '{name}' for {owner}, "
            "but its provenance record is incomplete."
        )

    credential = session.get(Credential, row.resource_id)
    if credential is None:
        # A fresh launch would quietly drop the binding here (the FK is
        # ON DELETE SET NULL) and run with no credentials at all. A rerun
        # promised to reuse the original resources, so say so instead.
        raise _conflict(
            f"Cannot rerun: credential '{name}' used by {owner} in the original "
            "run has been deleted."
        )
    return credential


def _pinned_runner_id(session: Session, play_snapshot: dict, original_run: Run) -> int | None:
    """The runner a pinned play's rerun must use.

    The snapshot records the pin as a *name* (``_snapshot_resource`` drops
    ``runner_id``), so prefer the runner the original run executed on — its id
    survives a rename. Fall back to the name when the original never reached a
    runner (it failed before scheduling).
    """
    name = play_snapshot.get("runner")
    if not name or play_snapshot.get("run_on") != "customer":
        return None
    if original_run.runner_id is not None:
        return original_run.runner_id
    runner = session.query(TenantKubernetesCluster).filter_by(name=name).first()
    if runner is None:
        raise _conflict(f"Cannot rerun: runner '{name}' the play was pinned to has been deleted.")
    return runner.id


def resolve_rerun(session: Session, original_run: Run) -> RerunResolution:
    """Rebuild ``original_run``'s execution inputs from its snapshots."""
    rows: list[RunResourceSnapshot] = (
        session.query(RunResourceSnapshot)
        .filter_by(run_id=original_run.id)
        .order_by(RunResourceSnapshot.id)
        .all()
    )
    if not rows:
        # Snapshot capture is best-effort at launch time, and runs predating
        # the provenance feature have none either.
        raise _conflict(
            f"Cannot rerun '{original_run.name}': it has no recorded resource "
            "provenance. Trigger the play directly to run it with its current "
            "resources."
        )

    by_type: dict[str, list[RunResourceSnapshot]] = {}
    for row in rows:
        by_type.setdefault(row.resource_type, []).append(row)

    play_rows = by_type.get("plays") or []
    if not play_rows:
        raise _conflict(
            f"Cannot rerun '{original_run.name}': its provenance record is missing "
            "the play configuration."
        )

    # name -> snapshot row, for resolving credential identity by name.
    credential_rows = {
        row.resource_name: row for row in by_type.get("credentials", []) if row.resource_name
    }
    live_credentials: dict[int, Credential] = {}

    def _credential_for(snapshot: dict, owner: str, key: str = "credential") -> Credential | None:
        credential = _resolve_credential(session, snapshot.get(key), credential_rows, owner)
        if credential is not None:
            live_credentials[credential.id] = credential
        return credential

    play_snapshot = _load_snapshot(play_rows[0])

    # --- Project (pinned fields, live credential) ---
    project = None
    project_rows = by_type.get("projects") or []
    if project_rows:
        snapshot = _load_snapshot(project_rows[0])
        project = _exec_view(
            _PROJECT_DEFAULTS,
            snapshot,
            credential=_credential_for(snapshot, f"project '{snapshot.get('name', '?')}'"),
            galaxy_credential=_credential_for(
                snapshot, f"project '{snapshot.get('name', '?')}'", "galaxy_credential"
            ),
        )

    # --- Inventory + hosts (pinned fields, live credentials) ---
    inventory = None
    inventory_rows = by_type.get("inventories") or []
    if inventory_rows:
        snapshot = _load_snapshot(inventory_rows[0])
        hosts = []
        for host_row in by_type.get("hosts", []):
            host_snapshot = _load_snapshot(host_row)
            host_name = host_snapshot.get("name", "") or host_row.resource_name
            hosts.append(
                _exec_view(
                    _HOST_DEFAULTS,
                    host_snapshot,
                    # The runner derives the per-host SSH key filename from the
                    # id (``host-<id>.key``); fall back to the row's own id so
                    # keys never collide if the snapshot omitted it.
                    id=host_snapshot.get("id", host_row.resource_id),
                    credential=_credential_for(host_snapshot, f"host '{host_name}'"),
                )
            )
        # Synced hosts are not pinned (snapshots can be megabytes): a rerun uses
        # the inventory source's latest sync, as AWX does.
        live_inventory = (
            session.get(Inventory, inventory_rows[0].resource_id)
            if inventory_rows[0].resource_id is not None
            else None
        )
        # `hosts` must override the snapshot's own value: it records host *names*,
        # and execution needs the objects built above.
        inventory = _exec_view(
            _INVENTORY_DEFAULTS,
            snapshot,
            hosts=hosts,
            source=live_inventory.source if live_inventory else None,
        )

    # --- Connected network (pinned identity, live config) ---
    live_network = None
    network_rows = by_type.get("connected-networks") or []
    if network_rows:
        row = network_rows[0]
        if row.resource_id is not None:
            live_network = session.get(ConnectedNetwork, row.resource_id)
            if live_network is None:
                raise _conflict(
                    f"Cannot rerun: connected network '{row.resource_name}' used by the "
                    "original run has been deleted."
                )

    exec_play = _exec_view(
        _PLAY_DEFAULTS,
        play_snapshot,
        project=project,
        inventory=inventory,
        connected_network=live_network,
        vault_credentials=_vault_credentials_for(play_snapshot, _credential_for),
        runner_id=_pinned_runner_id(session, play_snapshot, original_run),
    )

    return RerunResolution(
        exec_play=exec_play,
        pinned_snapshots=[row for row in rows if row.resource_type in PINNED_RESOURCE_TYPES],
        live_credentials=list(live_credentials.values()),
        live_network=live_network,
    )
