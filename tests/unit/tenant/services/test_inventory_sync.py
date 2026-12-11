"""Inventory sync: the pod's output encoding, reassembly, persistence, billing."""

import json
import subprocess
import sys
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from tenant.models.Credential import Credential, CredentialType
from tenant.models.Inventory import Inventory
from tenant.models.InventorySource import InventoryPlugin, InventorySource
from tenant.models.Run import Run
from tenant.models.RunLogChunk import RunLogChunk
from tenant.services import inventory_sync, vpn_hook
from tenant.services.inventory_sync import (
    _EMIT,
    _reassemble,
    fire_due_inventory_syncs,
    persist_synced_inventory,
    source_secret,
    sync_command,
)
from tenant.services.run_log_capture import INVENTORY_MARKER, _machine_source
from tenant.services.run_log_parsing import _completion_metadata
from tenant.services.runner_types import JobResult

pytestmark = pytest.mark.unit

INVENTORY = {
    "_meta": {"hostvars": {f"i-{n}": {"ansible_host": f"10.0.0.{n}"} for n in range(5000)}}
}


def _emit_lines(tmp_path, data) -> list[str]:
    """Run the pod's emit script for real on *data*."""
    (tmp_path / "inventory.json").write_text(json.dumps(data))
    code = _EMIT.replace("/tmp/inventory.json", str(tmp_path / "inventory.json"))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    return out.stdout.splitlines()


def test_emitted_slices_round_trip(tmp_path):
    lines = _emit_lines(tmp_path, INVENTORY)

    machine = [line for line in lines if INVENTORY_MARKER in line]
    assert len(machine) > 2  # several slices + END
    assert lines[-1] == "[Tauto · Inventory read: 5000 hosts]"
    assert json.loads(_reassemble(machine)) == INVENTORY
    # Each slice gets its own archive source, sorted in output order.
    sources = [_machine_source(line) for line in machine]
    assert sources == sorted(sources) and sources[-1] == "9-inventory:END:"


def test_reassemble_refuses_missing_slices(tmp_path):
    machine = [line for line in _emit_lines(tmp_path, INVENTORY) if INVENTORY_MARKER in line]
    assert _reassemble(machine[1:]) is None  # first slice lost
    assert _reassemble(machine[:-1]) is None  # no END line
    # A timestamp prefix (pod log timestamps) does not matter.
    assert _reassemble([f"2026-11-23T10:00:00Z {line}" for line in machine]) is not None


def test_sync_command_names_the_plugin_file():
    script = sync_command("aws_ec2")[2]
    assert "ansible-inventory -i /home/ansible/source/aws_ec2.yml --list --export" in script
    assert "set -x" not in script
    # Without these a failing plugin exits 0 with no hosts and wipes the snapshot.
    assert "ANSIBLE_INVENTORY_UNPARSED_FAILED=True" in script
    assert "ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED=True" in script


def test_source_secret_forces_the_plugin_and_carries_env_files():
    credential = SimpleNamespace(
        type=CredentialType.AWS, username="AKIA", password="enc", key="", inputs={}
    )
    source = SimpleNamespace(
        plugin=InventoryPlugin.AWS_EC2,
        config="plugin: evil.plugin\nregions: [eu-west-3]\n",
        credential=credential,
    )
    secret = source_secret(source, lambda _v: "s3cret")
    assert "plugin: amazon.aws.aws_ec2" in secret["aws_ec2.yml"]
    assert secret["env.AWS_SECRET_ACCESS_KEY"] == "s3cret"


@pytest.fixture
def scoped(tenant_db, monkeypatch):
    @contextmanager
    def scope(_namespace):
        yield tenant_db

    monkeypatch.setattr(inventory_sync, "session_scope", scope)
    inventory = Inventory(name="cloud")
    inventory.source = InventorySource(
        plugin=InventoryPlugin.AWS_EC2, last_sync_run_name="job-sync-cloud-1"
    )
    tenant_db.add(inventory)
    tenant_db.flush()
    return tenant_db, inventory.source


def _sync_run(db, source, status="succeeded", name="job-sync-cloud-1", lines=()):
    run = Run(name=name, status=status, kind="inventory_sync", inventory_source_id=source.id)
    db.add(run)
    db.flush()
    for i, line in enumerate(lines):
        db.add(
            RunLogChunk(
                run_id=run.id,
                source=f"{_machine_source(line)}{i}",
                generation=0,
                position=0,
                content=line,
            )
        )
    db.flush()
    return run


def test_finished_sync_stores_the_snapshot(scoped, tmp_path):
    db, source = scoped
    lines = [line for line in _emit_lines(tmp_path, INVENTORY) if INVENTORY_MARKER in line]
    run = _sync_run(db, source, lines=lines)

    persist_synced_inventory("ns", run.id, run.name)

    db.refresh(source)
    assert (source.host_count, source.last_error) == (5000, "")
    assert json.loads(source.snapshot) == INVENTORY


def test_failed_or_stale_sync_keeps_the_last_snapshot(scoped):
    db, source = scoped
    source.snapshot, source.host_count = '{"_meta": {}}', 3
    failed = _sync_run(db, source, status="failed")
    persist_synced_inventory("ns", failed.id, failed.name)
    db.refresh(source)
    assert source.host_count == 3 and "failed" in source.last_error

    stale = _sync_run(db, source, name="job-sync-cloud-0")  # an older sync, finishing late
    persist_synced_inventory("ns", stale.id, stale.name)
    db.refresh(source)
    assert "failed" in source.last_error  # untouched


def test_due_sync_is_claimed_once(scoped, monkeypatch):
    db, source = scoped
    now = datetime(2026, 11, 23, 10, tzinfo=UTC)
    source.cron, source.next_sync_at = "0 * * * *", now - timedelta(minutes=1)
    db.flush()
    started = []
    monkeypatch.setattr(
        inventory_sync,
        "start_sync",
        lambda ns, sid, user: started.append(sid) or JobResult("ok", 202, run_name="r"),
    )

    assert fire_due_inventory_syncs("ns", now) == 1
    assert fire_due_inventory_syncs("ns", now) == 0  # moved to the next hour
    assert started == [source.id]


def test_sync_runs_are_never_billable_even_without_logs():
    run = SimpleNamespace(
        kind="inventory_sync", playbook_started=None, runnedAt=None, started_at=None
    )
    values = _completion_metadata(run, datetime.now(UTC), logs="")
    assert values["playbook_started"] is False


def test_cloud_credential_needs_type_for_plugin():
    from tenant.services.inventory_source_service import PLUGIN_CREDENTIAL

    assert set(PLUGIN_CREDENTIAL) == set(InventoryPlugin)
    assert all(isinstance(t, CredentialType) for t in PLUGIN_CREDENTIAL.values())
    assert Credential  # imported for the model registry


def _network_source(network_type="wireguard"):
    return SimpleNamespace(
        id=7,
        plugin=InventoryPlugin.VMWARE_VM_INVENTORY,
        config="",
        connected_network=SimpleNamespace(
            id=3, name="dc-vpn", type=network_type, config='{"endpoint": "vpn.example.com:51820"}'
        ),
        credential=SimpleNamespace(
            name="vc",
            type=CredentialType.VMWARE,
            url="",
            username="admin",
            password="",
            key="",
            token="",
            inputs={"host": "vcenter.internal", "validate_certs": True},
            input_sources=[],
        ),
    )


@pytest.mark.parametrize(
    ("network_type", "http_proxy"), [("wireguard", None), ("tailscale", "127.0.0.1:1056")]
)
def test_a_sync_through_a_network_gets_the_vpn_sidecar(mocker, network_type, http_proxy):
    from tenant.services.runner_types import RunTarget

    runner = inventory_sync.InventorySyncRunner(vpn_adapter=object())
    attachment = SimpleNamespace(
        sidecar_container={"name": "job-1-vpn"},
        extra_volumes=[{"name": "vpn-status"}],
        extra_main_mounts=[{"name": "vpn-status"}],
        vpn_wait=True,
        cleanup_token="tok",
        socks5_proxy=None,
        http_proxy=http_proxy,
        secrets_to_create=[{"name": "job-1-vpn-wg", "data": {"wg0.conf": "x"}}],
    )
    build = mocker.MagicMock(return_value=attachment)
    reserve = mocker.MagicMock(return_value=3)
    mocker.patch.object(
        vpn_hook,
        "_backend",
        SimpleNamespace(build_attachment=build, reserve_network=reserve),
    )
    mocker.patch.object(inventory_sync, "resolve_cloud_image", return_value="cloud:test")
    mocker.patch.object(inventory_sync, "namespace_cipher")
    mocker.patch.object(runner, "_resolve_target", return_value=RunTarget("tauto"))
    kube = mocker.MagicMock()
    kube.create_secret.return_value = (True, "", 201)
    kube.create_job.return_value = (True, "ok", 201)
    mocker.patch.object(runner, "_init_kube_manager", return_value=kube)
    mocker.patch.object(runner, "_ensure_namespace_and_no_duplicate", return_value=True)
    stream = mocker.patch.object(
        runner, "_start_log_streaming", return_value=JobResult("ok", 202, run_name="job-1")
    )

    result = runner.run(_network_source(network_type), "", "job-1", "tenant-a", "bob")

    assert result.status_code == 202
    assert build.call_args.args[1] == "job-1"
    assert reserve.call_args.args[2].name == "dc-vpn"
    assert [c.args[0] for c in kube.create_secret.call_args_list] == [
        "job-1-source",
        "job-1-vpn-wg",
    ]
    job = kube.create_job.call_args
    assert job.kwargs["sidecar_containers"] == [{"name": "job-1-vpn"}]
    script = job.args[3][2]
    assert "/vpn-status/ready" in script  # waits for the tunnel
    # A userspace tunnel's HTTP proxy reaches the SDKs and pyVmomi alike.
    assert ("HTTPS_PROXY=http://127.0.0.1:1056" in script) == bool(http_proxy)
    assert ("VMWARE_PROXY_HOST=127.0.0.1 VMWARE_PROXY_PORT=1056" in script) == bool(http_proxy)
    assert stream.call_args.kwargs["vpn_cleanup_token"] == "tok"
    assert stream.call_args.kwargs["vpn_container_name"] == "job-1-vpn"


def test_sync_command_waits_for_the_vpn_only_with_one():
    assert "/vpn-status/ready" in sync_command("aws_ec2", vpn_wait=True)[2]
    assert "/vpn-status" not in sync_command("aws_ec2")[2]


def test_detached_source_keeps_the_network_and_input_sources(tenant_db):
    from tenant.models.ConnectedNetwork import ConnectedNetwork
    from tenant.models.Credential import CredentialInputSource

    store = Credential(
        name="vault", type=CredentialType.HASHICORP_VAULT, url="https://v.example.com"
    )
    tenant_db.add(store)
    tenant_db.flush()
    credential = Credential(name="vc", type=CredentialType.VMWARE, inputs={"host": "vc"})
    credential.input_sources = [
        CredentialInputSource(field="password", source_credential_id=store.id, path="vc/admin")
    ]
    network = ConnectedNetwork(name="dc-vpn", type="wireguard")
    network.config = "{}"
    inventory = Inventory(name="dc")
    inventory.source = InventorySource(
        plugin=InventoryPlugin.VMWARE_VM_INVENTORY, credential=credential, connected_network=network
    )
    tenant_db.add(inventory)
    tenant_db.flush()
    tenant_db.refresh(credential)

    detached = inventory_sync._detached_source(inventory.source)

    assert detached.connected_network.name == "dc-vpn"
    assert detached.connected_network.config == "{}"
    source = detached.credential.input_sources[0]
    assert (source.field, source.path, source.source.url) == (
        "password",
        "vc/admin",
        "https://v.example.com",
    )
