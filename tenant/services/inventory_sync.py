"""Inventory sync: run a cloud inventory plugin in a runner pod, keep its output.

A sync is a Run of kind ``inventory_sync`` (no play, never billed) that goes
through the same machinery as a play run: runner selection, Job, monitor, log
capture and cleanup. The pod runs ``ansible-inventory --list --export`` and
prints the result as base64 slices on machine lines (``INVENTORY_MARKER``),
which log capture archives out of the human log. When the run ends,
``persist_synced_inventory`` reassembles them into the source's snapshot.

Only the sync started last may write the snapshot: launching stamps
``last_sync_run_name`` first, and an older sync finishing late finds a
different name there and changes nothing.
"""

import base64
import json
import posixpath
from datetime import UTC, datetime
from functools import partial
from types import SimpleNamespace

import yaml
from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from sqlalchemy import select, update

from shared.crypto.fernet import namespace_cipher
from shared.database.session import session_scope
from shared.observability.logging import get_logger
from tenant.models.InventorySource import InventorySource
from tenant.models.Run import Run
from tenant.models.RunLogChunk import RunLogChunk
from tenant.services import vpn_hook
from tenant.services.ansible_command import vpn_wait_command
from tenant.services.ansible_images import resolve_cloud_image
from tenant.services.cloud_credentials import SOURCE_DIR, cloud_env
from tenant.services.credential_secrets import SecretLookupError
from tenant.services.inventory_snapshot import SnapshotError, parse_snapshot
from tenant.services.job_naming import generate_job_name
from tenant.services.monitor_admission import admitted_run, capacity_error
from tenant.services.playbook_runner import PlaybookRunner
from tenant.services.run_claims import releases_run_claims
from tenant.services.run_log_capture import INVENTORY_MARKER
from tenant.services.run_preflight import PreflightArtifacts
from tenant.services.run_runtime import runner_runtime_class
from tenant.services.run_state import TERMINAL_STATUSES
from tenant.services.run_termination import TerminationReason
from tenant.services.run_timeout import get_job_timeout_seconds
from tenant.services.runner_types import JobResult

logger = get_logger(__name__)

RUN_KIND = "inventory_sync"
# Base64 characters per machine line, well under the 256 KiB machine-line bound.
SLICE_CHARS = 49152

# Prints the inventory as "TAUTO_INVENTORY <seq> <slice>" lines, then
# "TAUTO_INVENTORY END <count>". Python is the venv's, so json/base64 are there.
_EMIT = f"""
import base64, json
with open("/tmp/inventory.json") as f:
    data = json.load(f)
hosts = len((data.get("_meta") or {{}}).get("hostvars") or {{}})
b = base64.b64encode(json.dumps(data, separators=(",", ":")).encode()).decode()
n = 0
for i in range(0, len(b), {SLICE_CHARS}):
    print(f"{INVENTORY_MARKER}{{n:08d}} {{b[i:i + {SLICE_CHARS}]}}")
    n += 1
print(f"{INVENTORY_MARKER}END {{n}}")
print(f"[Tauto · Inventory read: {{hosts}} hosts]")
"""


def sync_command(plugin: str, vpn_wait: bool = False, http_proxy: str | None = None) -> list[str]:
    """The sync pod's command. *plugin* is an ``InventoryPlugin`` value (safe).

    *vpn_wait*: the pod has a VPN sidecar; wait for its tunnel first.
    *http_proxy*: the sidecar's HTTP CONNECT proxy (``host:port``, set by the
    provider, not the user), for a userspace tunnel (Tailscale). The cloud SDKs
    read ``HTTPS_PROXY``; pyVmomi doesn't, so vmware_vm_inventory gets its
    ``proxy_host``/``proxy_port`` through their env vars.
    """
    wait = vpn_wait_command() if vpn_wait else ""
    proxy = ""
    if http_proxy:
        host, port = http_proxy.rsplit(":", 1)
        url = f"http://{host}:{int(port)}"
        proxy = (
            f"export HTTPS_PROXY={url} HTTP_PROXY={url}"
            f" VMWARE_PROXY_HOST={host} VMWARE_PROXY_PORT={int(port)}"
        )
    script = f"""set -eu
{wait}
{proxy}
cd /home/ansible
# Cloud credentials arrive as one Secret file per variable; never echoed.
for f in {SOURCE_DIR}/env.*; do
  [ -e "$f" ] || continue
  export "${{f#{SOURCE_DIR}/env.}}=$(cat "$f")"
done
echo "[Tauto · Syncing inventory with {plugin}]"
# A plugin that cannot parse (bad credential, unreachable API) only warns by
# default and exits 0 with an empty inventory, which would wipe the snapshot.
export ANSIBLE_INVENTORY_UNPARSED_FAILED=True ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED=True
ansible-inventory -i {SOURCE_DIR}/{plugin}.yml --list --export --output /tmp/inventory.json
python3 - <<'PY'
{_EMIT}
PY
"""
    return ["/bin/sh", "-c", script]


def source_secret(source, decrypt) -> dict[str, str]:
    """The sync Secret: plugin file, one ``env.<NAME>`` file per variable, key files."""
    from tenant.services.inventory_source_service import plugin_config

    env, files = cloud_env(source.credential, decrypt)
    data = {f"{source.plugin.value}.yml": yaml.safe_dump(plugin_config(source))}
    data |= {f"env.{name}": value for name, value in env.items()}
    data |= {posixpath.basename(path): content for path, content in files.items()}
    return data


class InventorySyncRunner(PlaybookRunner):
    """Submits a sync Job; monitor, capture and cleanup are the play run's."""

    @admitted_run
    @releases_run_claims
    def run(self, source, fernet_key, job_name, namespace, user_id, **_kwargs) -> JobResult:  # type: ignore[override]
        self._run_fields = {"kind": RUN_KIND, "inventory_source_id": source.id}
        network = getattr(source, "connected_network", None)
        # Auto target only; a connected network is reserved like a play's.
        target, target_error = self._target_for_play(
            namespace,
            SimpleNamespace(run_on="auto", runner_id=None, connected_network=network),
            job_name,
        )
        fail = partial(
            self._fail_run, job_name, namespace, user_id, None, target=target, exec_overrides=None
        )
        image = resolve_cloud_image()
        if image is None:
            return fail(
                "Inventory syncs are not set up on this server (ANSIBLE_CLOUD_IMAGE)",
                503,
                TerminationReason.PREFLIGHT_FAILED,
            )
        if source.credential is None:
            return fail(
                "The inventory source has no cloud credential",
                422,
                TerminationReason.PREFLIGHT_FAILED,
            )
        cipher = namespace_cipher(namespace)
        try:
            secret = source_secret(source, lambda v: cipher.decrypt(v.encode()).decode())
        except SecretLookupError as e:
            return fail(str(e), 502, TerminationReason.PREFLIGHT_FAILED)
        except (InvalidToken, ValueError) as e:
            message = (
                f"Credential '{source.credential.name}' cannot be decrypted; re-save it."
                if isinstance(e, InvalidToken)
                else str(e)
            )
            return fail(message, 422, TerminationReason.PREFLIGHT_FAILED)

        # The VPN sidecar. A userspace one (Tailscale) also gives an HTTP proxy.
        artifacts = PreflightArtifacts("{}")
        if network is not None:
            if (vpn := vpn_hook.backend()) is None:
                return fail(vpn_hook.UNAVAILABLE, 422, TerminationReason.PREFLIGHT_FAILED)
            try:
                attachment = vpn.build_attachment(network, job_name, self._vpn_adapter)
            except ValueError as e:
                return fail(
                    f"Connected network '{network.name}' has an invalid configuration: {e}",
                    422,
                    TerminationReason.PREFLIGHT_FAILED,
                )
            except Exception as e:
                logger.exception(
                    "inventory_sync.vpn_failed", run_name=job_name, network=network.name
                )
                return fail(
                    f"Connected network '{network.name}' failed to provision: {e}",
                    502,
                    TerminationReason.PREFLIGHT_FAILED,
                )
            artifacts = PreflightArtifacts(
                "{}",
                vpn_attachment=attachment,
                vpn_cleanup_token=getattr(attachment, "cleanup_token", None),
                vpn_network_type=str(network.type),
                vpn_network_config=json.loads(network.config),
            )
        attachment = artifacts.vpn_attachment

        try:
            if target_error:
                self._cleanup_with_artifacts(job_name, namespace, artifacts)
                return fail(target_error, 422, TerminationReason.CLUSTER_UNREACHABLE)
            self._kube_manager = self._init_kube_manager(namespace, target)
            if not self._kube_manager:
                self._cleanup_with_artifacts(job_name, namespace, artifacts)
                return fail(
                    "Failed to connect to Kubernetes cluster",
                    503,
                    TerminationReason.CLUSTER_UNREACHABLE,
                )
            if not self._ensure_namespace_and_no_duplicate(job_name, namespace):
                return JobResult(
                    "Job already exists or namespace creation failed",
                    400,
                    success=False,
                    run_name=job_name,
                )
            ok, _, _ = self._kube_manager.create_secret(f"{job_name}-source", namespace, secret)
            if not ok:
                self._cleanup_with_artifacts(job_name, namespace, artifacts)
                return fail(
                    "Failed to create sync resources", 500, TerminationReason.SUBMISSION_FAILED
                )
            if attachment is not None:
                vpn_failure = self._create_vpn_secrets(job_name, namespace, artifacts)
                if vpn_failure is not None:
                    return vpn_failure
            assert self._monitor_reservation is not None
            if not self._monitor_reservation.active():
                self._cleanup_with_artifacts(job_name, namespace, artifacts)
                raise capacity_error()
            max_execution_time = get_job_timeout_seconds()
            success, message, code = self._kube_manager.create_job(
                job_name,
                namespace,
                image,
                sync_command(
                    source.plugin.value,
                    vpn_wait=bool(attachment and attachment.vpn_wait),
                    http_proxy=getattr(attachment, "http_proxy", None),
                ),
                "Never",
                [
                    {
                        "name": "source-volume",
                        "secret_name": f"{job_name}-source",
                        "mount_path": SOURCE_DIR,
                        "source_type": "secret",
                    }
                ],
                max_execution_time,
                sidecar_containers=[attachment.sidecar_container] if attachment else None,
                extra_volumes=attachment.extra_volumes if attachment else None,
                extra_main_mounts=attachment.extra_main_mounts if attachment else None,
                runtime_class=runner_runtime_class(target.execution_target, attachment),
            )
            if not success:
                self._cleanup_with_artifacts(job_name, namespace, artifacts)
                return JobResult(message, code, success=False, run_name=job_name)
            logger.info(
                "inventory_sync.submitted",
                run_name=job_name,
                namespace=namespace,
                plugin=source.plugin.value,
                execution_target=target.execution_target,
                vpn=attachment is not None,
            )
        except HTTPException:
            raise
        except Exception:
            logger.exception(
                "inventory_sync.submit_crashed", run_name=job_name, namespace=namespace
            )
            self._cleanup_with_artifacts(job_name, namespace, artifacts)
            return fail(
                "Error during job creation; see server logs.",
                500,
                TerminationReason.SUBMISSION_FAILED,
            )
        return self._start_log_streaming(
            job_name,
            namespace,
            user_id,
            None,
            max_execution_time,
            target=target,
            vpn_container_name=f"{job_name}-vpn" if attachment else None,
            vpn_cleanup_token=artifacts.vpn_cleanup_token,
        )


def _detached_credential(credential):
    """A credential's columns and input sources (with their stores), off the session."""
    if credential is None:
        return None
    return SimpleNamespace(
        name=credential.name,
        type=credential.type,
        url=credential.url,
        username=credential.username,
        password=credential.password,
        key=credential.key,
        token=credential.token,
        inputs=dict(credential.inputs or {}),
        input_sources=[
            SimpleNamespace(
                field=s.field,
                path=s.path,
                key=s.key,
                version=s.version,
                source=_detached_credential(s.source),
            )
            for s in getattr(credential, "input_sources", None) or []
        ],
    )


def _detached_source(source: InventorySource):
    """What the runner reads, copied out so it outlives the session."""
    credential = source.credential
    network = source.connected_network
    return SimpleNamespace(
        id=source.id,
        plugin=source.plugin,
        config=source.config,
        connected_network=(
            SimpleNamespace(
                id=network.id, name=network.name, type=network.type, config=network.config
            )
            if network
            else None
        ),
        credential=_detached_credential(credential),
    )


def start_sync(namespace: str, source_id: int, user: str) -> JobResult:
    """Launch a sync of one source; the result names the sync run."""
    with session_scope(namespace) as session:
        source = session.get(InventorySource, source_id)
        if source is None or source.inventory is None:
            return JobResult("Inventory source not found", 404, success=False)
        job_name = generate_job_name(f"sync-{source.inventory.name}")
        source.last_sync_run_name = job_name
        detached = _detached_source(source)
        session.commit()
    return InventorySyncRunner().run(detached, "", job_name, namespace, user)


def _reassemble(lines) -> str | None:
    """The inventory JSON from archived machine lines, or None if any slice is missing."""
    slices: dict[int, str] = {}
    count: int | None = None
    for line in lines:
        start = line.find(INVENTORY_MARKER)
        if start < 0:
            continue
        seq, _, payload = line[start + len(INVENTORY_MARKER) :].strip().partition(" ")
        if seq == "END":
            count = int(payload) if payload.isdigit() else None
        elif seq.isdigit():
            slices[int(seq)] = payload
    if count is None or sorted(slices) != list(range(count)):
        return None
    try:
        return base64.b64decode("".join(slices[i] for i in range(count))).decode()
    except (ValueError, UnicodeDecodeError):
        return None


def _archived_lines(session, run_id: int) -> list[str]:
    rows = session.execute(
        select(RunLogChunk.source, RunLogChunk.content)
        .where(
            RunLogChunk.run_id == run_id,
            RunLogChunk.source.startswith("9-inventory:"),
            RunLogChunk.generation == 0,
        )
        .order_by(RunLogChunk.source, RunLogChunk.position)
    )
    lines: dict[str, str] = {}
    for source, content in rows:
        lines[source] = lines.get(source, "") + content
    return list(lines.values())


def persist_synced_inventory(namespace: str, run_id: int, job_name: str) -> None:
    """Store a finished sync's output on its source. Idempotent; never raises."""
    try:
        with session_scope(namespace) as session:
            run = session.get(Run, run_id)
            if (
                run is None
                or run.kind != RUN_KIND
                or run.inventory_source_id is None
                or run.status not in TERMINAL_STATUSES
            ):
                return
            values: dict = {"last_error": ""}
            if run.status != "succeeded":
                values["last_error"] = f"Sync {run.status}; see run {job_name}"
            elif (raw := _reassemble(_archived_lines(session, run_id))) is None:
                values["last_error"] = f"Sync output incomplete; see run {job_name}"
            else:
                try:
                    snapshot = parse_snapshot(raw)
                except SnapshotError as e:
                    values["last_error"] = str(e)[:1024]
                else:
                    values |= {
                        "snapshot": raw,
                        "host_count": len(snapshot.hostvars),
                        "synced_at": run.finished_at or datetime.now(UTC),
                    }
            # Only the latest sync may write (see the module docstring).
            session.execute(
                update(InventorySource)
                .where(
                    InventorySource.id == run.inventory_source_id,
                    InventorySource.last_sync_run_name == job_name,
                )
                .values(**values)
            )
            session.commit()
            logger.info(
                "inventory_sync.finished",
                run_name=job_name,
                namespace=namespace,
                status=run.status,
                hosts=values.get("host_count"),
                error=values["last_error"] or None,
            )
    except Exception:
        logger.exception("inventory_sync.persist_failed", run_name=job_name, namespace=namespace)


def fire_due_inventory_syncs(namespace: str, now: datetime) -> int:
    """Start every enabled scheduled sync that is due; return how many started.

    Each due tick is claimed by moving ``next_sync_at`` with a conditional
    UPDATE first, so one replica starts it (as play schedules do).
    """
    from tenant.services.schedule_service import next_fire

    with session_scope(namespace) as session:
        due = [
            (source.id, source.cron, source.timezone, source.next_sync_at)
            for source in session.query(InventorySource).filter(
                InventorySource.enabled.is_(True),
                InventorySource.cron != "",
                InventorySource.next_sync_at.is_not(None),
                InventorySource.next_sync_at <= now,
            )
        ]
    started = 0
    for source_id, cron, timezone, seen in due:
        with session_scope(namespace) as session:
            claimed = (
                session.query(InventorySource)
                .filter(InventorySource.id == source_id, InventorySource.next_sync_at == seen)
                .update({"next_sync_at": next_fire(cron, timezone, now)}, synchronize_session=False)
            )
            session.commit()
        if claimed != 1:
            continue
        try:
            result = start_sync(namespace, source_id, f"schedule:sync-{source_id}")
        except Exception as e:  # one failing source must not stop the others
            logger.error("inventory_sync.schedule_failed", namespace=namespace, error=e)
            continue
        started += result.success
    return started
