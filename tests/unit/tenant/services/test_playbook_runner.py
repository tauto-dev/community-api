import itertools
import subprocess
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from cryptography.fernet import Fernet

from shared.crypto.fernet import fernet_cipher
from tenant.services import run_state, runner_cancel, runner_inputs, runner_persistence
from tenant.services.playbook_runner import PlaybookRunner
from tenant.services.run_log_parsing import _playbook_started
from tenant.services.run_preflight import (
    PreflightArtifacts,
    PreflightError,
    _galaxy_server,
    _vault_secrets,
    run_preflight,
)
from tenant.services.run_state import _compose_run_log
from tenant.services.run_termination import TerminationReason, build_termination_notice
from tenant.services.runner_types import (
    AnsibleCommandConfig,
    CredentialDecryptionError,
    RunTarget,
)
from tenant.services.vpn_proxy import _build_socks5_ssh_args_export


@pytest.fixture(autouse=True)
def _no_redis_monitor_lease(monkeypatch):
    """run() takes a run-monitor lease in Redis under the run's key; the tests
    here reuse one key, and parallel workers sharing a Redis would take it
    from each other (a 503 "capacity exhausted"). Admission still runs."""
    monkeypatch.setattr("tenant.services.monitor_capacity.claim_run_monitor", lambda *args: True)


STOP_NOTICE = build_termination_notice(
    TerminationReason.USER_CANCELLED, "Run cancelled from the dashboard."
)

pytestmark = pytest.mark.unit


def test_playbook_started_decides_whether_a_run_is_chargeable():
    """Billing gates on this, so all three outcomes matter: a play banner means
    execution happened (billable, pass or fail), logs without one mean the run
    died in setup (free), and no logs at all means unknown — which must stay
    billable rather than silently zeroing an invoice."""
    assert _playbook_started("PLAY [web tier] ****\nTASK [ping] ***\n") is True
    # Ansible colourises the banner; the marker must survive the escape prefix.
    assert _playbook_started("\x1b[0;32mPLAY [db] ******\x1b[0m\n") is True
    assert _playbook_started("Waiting for VPN sidecar...\nERROR! git clone failed\n") is False
    assert _playbook_started("") is None
    assert _playbook_started(None) is None


def test_playbook_started_survives_the_kubernetes_timestamp_prefix():
    """The shape logs actually have in storage.

    Pods are read with ``timestamps=True``, so every stored line carries an
    RFC3339 prefix. The bare-banner cases above all passed while real runs were
    classified as never-started — free, and skipped by the usage reporter — so
    the production line shape has to be asserted explicitly.
    """
    logs = (
        "2026-08-01T17:51:19.000000000Z Waiting for VPN sidecar...\n"
        "2026-08-01T17:51:29.305142389Z PLAY [test] ****************************\n"
        "2026-08-01T17:51:46.650474154Z TASK [Goodbye world] *******************\n"
    )
    assert _playbook_started(logs) is True

    # A timestamped run that genuinely died before any play stays unbillable.
    setup_only = (
        "2026-08-01T10:21:58.406879000Z Waiting for VPN sidecar...\n"
        "2026-08-01T10:23:04.994630000Z ERROR! git clone failed\n"
    )
    assert _playbook_started(setup_only) is False


def test_build_ansible_command_includes_optional_flags_and_git_auth():
    config = AnsibleCommandConfig(
        project_url="https://github.com/acme/repo.git",
        branch="main",
        playbook_path="/playbooks/site.yml",
        project_dir="repo",
        has_environment=True,
        verbosity=3,
        check_mode=True,
        diff_mode=True,
        tags="deploy,db",
        skip_tags="slow",
        limit="web",
        forks=20,
        become=True,
        connection_timeout=45,
        has_git_auth=True,
    )

    command = PlaybookRunner._build_ansible_command(config)

    assert command[:2] == ["/bin/sh", "-c"]
    script = command[2]
    # git-auth secret is mounted read-only, then copied to a writable file before clone
    assert (
        "install -m 600 /home/ansible/.git-credentials-src /home/ansible/.git-credentials" in script
    )
    assert (
        "git -c 'credential.helper=store --file=/home/ansible/.git-credentials' clone -b main -- https://github.com/acme/repo.git repo"
        in script
    )
    assert (
        "ansible-playbook -i inventory/inventory.json -e @env/env.yml -vvv --check --diff --tags deploy,db --skip-tags slow --limit web --forks 20 --become --timeout 45 repo/playbooks/site.yml"
        in script
    )


def test_build_ansible_command_installs_requirement_files_between_clone_and_playbook(tmp_path):
    config = AnsibleCommandConfig(
        project_url="https://github.com/acme/repo.git",
        branch="main",
        playbook_path="/site.yml",
        project_dir="repo",
    )
    script = PlaybookRunner._build_ansible_command(config)[2]

    install = script[script.index("if [ -f repo/collections") : script.index("ansible-playbook")]
    assert script.index("clone -b main") < script.index(install)

    # Run just the install step against a repo that has two of the three files,
    # with ansible-galaxy stubbed to record what it was asked to install.
    (tmp_path / "repo" / "collections").mkdir(parents=True)
    (tmp_path / "repo" / "collections" / "requirements.yml").write_text("collections: []")
    (tmp_path / "repo" / "requirements.yml").write_text("roles: []")
    (tmp_path / "bin").mkdir()
    stub = tmp_path / "bin" / "ansible-galaxy"
    stub.write_text('#!/bin/sh\necho "$@" >> calls.log\n')
    stub.chmod(0o755)
    subprocess.run(
        ["/bin/sh", "-c", f"set -eu; {install}"],
        cwd=tmp_path,
        env={"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin"},
        check=True,
    )

    assert (tmp_path / "calls.log").read_text().splitlines() == [
        "collection install -r repo/collections/requirements.yml",
        "install -r repo/requirements.yml",
    ]


@pytest.mark.parametrize(
    ("vault_ids", "expected"),
    [
        ([""], "--vault-password-file /home/ansible/vault/vault-pass-0"),
        (["prod"], "--vault-id prod@/home/ansible/vault/vault-pass-0"),
        (
            ["dev", "prod"],
            "--vault-id dev@/home/ansible/vault/vault-pass-0 "
            "--vault-id prod@/home/ansible/vault/vault-pass-1",
        ),
    ],
)
def test_build_ansible_command_passes_the_vault_password_files(vault_ids, expected):
    config = AnsibleCommandConfig(
        project_url="https://github.com/acme/repo.git",
        branch="main",
        playbook_path="/site.yml",
        project_dir="repo",
        vault_ids=vault_ids,
    )

    script = PlaybookRunner._build_ansible_command(config)[2]

    assert f"{expected} repo/site.yml" in script


def test_galaxy_server_and_token_reach_only_ansible_galaxy(tmp_path):
    config = AnsibleCommandConfig(
        project_url="https://github.com/acme/repo.git",
        branch="main",
        playbook_path="/site.yml",
        project_dir="repo",
        galaxy_url="https://hub.example.com/api/galaxy/",
        has_galaxy_token=True,
    )
    script = PlaybookRunner._build_ansible_command(config)[2]
    install = script[script.index("if [ -f repo/collections") : script.index("ansible-playbook")]

    (tmp_path / "repo" / "collections").mkdir(parents=True)
    (tmp_path / "repo" / "collections" / "requirements.yml").write_text("collections: []")
    (tmp_path / "bin").mkdir()
    stub = tmp_path / "bin" / "ansible-galaxy"
    stub.write_text(
        "#!/bin/sh\n"
        'echo "$ANSIBLE_GALAXY_SERVER_LIST $ANSIBLE_GALAXY_SERVER_HUB_URL '
        '$ANSIBLE_GALAXY_SERVER_HUB_TOKEN" >> calls.log\n'
    )
    stub.chmod(0o755)
    token = tmp_path / "token"
    token.write_text("hub-token")
    install = install.replace("/home/ansible/galaxy/token", str(token))
    subprocess.run(
        [
            "/bin/sh",
            "-c",
            f'set -eu; {install} echo "after=${{ANSIBLE_GALAXY_SERVER_HUB_TOKEN:-}}" >> calls.log',
        ],
        cwd=tmp_path,
        env={"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin"},
        check=True,
    )

    assert (tmp_path / "calls.log").read_text().splitlines() == [
        "hub https://hub.example.com/api/galaxy/ hub-token",
        # Not exported: the playbook that runs next never sees the token.
        "after=",
    ]


def test_secrets_are_readable_by_the_run_user_through_fs_group():
    volumes = PlaybookRunner._get_configmap_volumes(
        "job-1", False, has_ssh_keys=True, has_vault=True, has_galaxy_token=True
    )

    secrets = {v["name"]: v for v in volumes if v["source_type"] == "secret"}
    assert secrets["vault-volume"]["secret_name"] == "job-1-vault"
    # Root-owned Secret files: 0400 would lock the run user (uid 1000) out.
    assert secrets["vault-volume"]["default_mode"] == 0o440
    assert secrets["ssh-keys-volume"]["default_mode"] == 0o440
    assert secrets["galaxy-volume"]["secret_name"] == "job-1-galaxy"
    assert secrets["galaxy-volume"]["default_mode"] == 0o440


def _vault_credential(fernet, **credential):
    defaults = {
        "name": "vault-prod",
        "username": "",
        "password": fernet.encrypt(b"s3cret").decode(),
    }
    return SimpleNamespace(**{**defaults, **credential})


def _vault_play(fernet, **credential):
    return SimpleNamespace(vault_credentials=[_vault_credential(fernet, **credential)])


def test_preflight_decrypts_the_vault_passwords(monkeypatch):
    fernet = Fernet(Fernet.generate_key())
    monkeypatch.setattr("tenant.services.run_preflight.namespace_cipher", lambda ns: fernet)

    assert run_preflight_vault(_vault_play(fernet, username="prod")) == [("prod", "s3cret")]
    assert run_preflight_vault(_vault_play(fernet)) == [("", "s3cret")]
    assert run_preflight_vault(SimpleNamespace(vault_credentials=[])) == []
    two = SimpleNamespace(
        vault_credentials=[
            _vault_credential(fernet, username="dev"),
            _vault_credential(fernet, name="vault-2", username="prod"),
        ]
    )
    assert run_preflight_vault(two) == [("dev", "s3cret"), ("prod", "s3cret")]


@pytest.mark.parametrize(
    ("ids", "message"),
    [(["dev", ""], "needs a vault ID"), (["dev", "dev"], "share a vault ID")],
)
def test_preflight_needs_distinct_ids_for_several_vaults(monkeypatch, ids, message):
    fernet = Fernet(Fernet.generate_key())
    monkeypatch.setattr("tenant.services.run_preflight.namespace_cipher", lambda ns: fernet)
    play = SimpleNamespace(
        vault_credentials=[_vault_credential(fernet, username=vault_id) for vault_id in ids]
    )

    with pytest.raises(PreflightError, match=message):
        run_preflight_vault(play)


def _galaxy_play(url="https://hub.example.com/", token="", auth_url=""):
    galaxy = SimpleNamespace(name="hub", url=url, token=token, auth_url=auth_url)
    return SimpleNamespace(project=SimpleNamespace(galaxy_credential=galaxy))


def test_preflight_reads_the_project_galaxy_server(monkeypatch):
    fernet = Fernet(Fernet.generate_key())
    monkeypatch.setattr("tenant.services.run_preflight.namespace_cipher", lambda ns: fernet)
    token = fernet.encrypt(b"t0k").decode()
    sso = "https://sso.example.com/token"

    assert _galaxy_server(_galaxy_play(token=token, auth_url=sso), "ns", "k") == (
        "https://hub.example.com/",
        sso,
        "t0k",
    )
    assert _galaxy_server(_galaxy_play(), "ns", "k") == ("https://hub.example.com/", "", "")
    assert _galaxy_server(SimpleNamespace(project=None), "ns", "k") == ("", "", "")
    with pytest.raises(PreflightError, match="https://"):
        _galaxy_server(_galaxy_play(url="http://hub"), "ns", "k")
    with pytest.raises(PreflightError, match="SSO token URL"):
        _galaxy_server(_galaxy_play(auth_url="http://sso"), "ns", "k")


@pytest.mark.parametrize(
    ("credential", "message"),
    [
        ({"username": "bad@id"}, "invalid vault ID"),
        ({"password": ""}, "no vault password"),
        ({"password": Fernet(Fernet.generate_key()).encrypt(b"x").decode()}, "cannot be decrypted"),
    ],
)
def test_preflight_rejects_unusable_vault_credentials(monkeypatch, credential, message):
    fernet = Fernet(Fernet.generate_key())
    monkeypatch.setattr("tenant.services.run_preflight.namespace_cipher", lambda ns: fernet)

    with pytest.raises(PreflightError, match=message) as exc_info:
        run_preflight_vault(_vault_play(fernet, **credential))
    assert exc_info.value.status_code == 422


def test_decrypt_credentials_supports_git_tokens(monkeypatch):
    key = Fernet.generate_key()
    # The credential is under its namespace's data key; stand in for it.
    monkeypatch.setattr(runner_inputs, "namespace_cipher", lambda _ns: fernet_cipher(key))
    encrypted = Fernet(key).encrypt(b"secret-token").decode()
    play = SimpleNamespace(
        project=SimpleNamespace(
            credential=SimpleNamespace(
                type="git",
                username="octocat",
                token=encrypted,
                password="",
            )
        )
    )

    username, password = PlaybookRunner._decrypt_credentials(play, key, "acme")

    assert (username, password) == ("octocat", "secret-token")


def test_decrypt_credentials_raises_for_invalid_fernet_key(monkeypatch):
    other = Fernet.generate_key()
    monkeypatch.setattr(runner_inputs, "namespace_cipher", lambda _ns: fernet_cipher(other))
    play = SimpleNamespace(
        project=SimpleNamespace(
            credential=SimpleNamespace(
                type="git", username="octocat", token="bad-token", password=""
            )
        )
    )

    with pytest.raises(CredentialDecryptionError):
        PlaybookRunner._decrypt_credentials(play, other, "acme")


def test_create_job_resources_rolls_back_when_secret_creation_fails():
    runner = PlaybookRunner()
    runner._kube_manager = MagicMock()
    runner._kube_manager.create_configmap.return_value = (True, "ok", 201)
    runner._kube_manager.create_secret.side_effect = [
        (True, "ok", 201),  # inventory secret
        (False, "boom", 500),  # git-auth secret
    ]
    play = SimpleNamespace(environment="a: 1")
    artifacts = PreflightArtifacts(inventory_json='{"all": {"hosts": {}}}')

    result = runner._create_job_resources(
        "job-1", "tenant-a", play, "https://user:pass@example.com", artifacts
    )

    assert result is False
    runner._kube_manager.delete_configmap.assert_any_call("job-1-env", "tenant-a")
    runner._kube_manager.delete_secret.assert_any_call("job-1-inventory", "tenant-a")


def test_create_job_resources_stores_inventory_and_ssh_keys_as_secrets():
    runner = PlaybookRunner()
    runner._kube_manager = MagicMock()
    runner._kube_manager.create_configmap.return_value = (True, "ok", 201)
    runner._kube_manager.create_secret.return_value = (True, "ok", 201)
    play = SimpleNamespace(environment="")
    artifacts = PreflightArtifacts(
        inventory_json='{"all": {"hosts": {}}}',
        ssh_key_files={"host-3.key": "PEM"},
    )

    assert runner._create_job_resources("job-1", "tenant-a", play, None, artifacts) is True
    created = [c.args[0] for c in runner._kube_manager.create_secret.call_args_list]
    assert created == ["job-1-inventory", "job-1-ssh-keys"]


def _exec_play(environment: str):
    return SimpleNamespace(
        environment=environment,
        project=SimpleNamespace(
            url="https://git.example.com/acme/infra.git",
            path="site.yml",
            branch="main",
            credential=None,
        ),
        forks=5,
        connection_timeout=30,
        tags="",
        skip_tags="",
        limit="",
        verbosity=0,
        check_mode=False,
        diff_mode=False,
        become=False,
    )


@pytest.mark.parametrize(
    ("environment", "expected"),
    [("who: play", True), ("", False), ("# only a comment\n", False)],
)
def test_build_run_config_passes_play_vars_only_when_there_are_some(environment, expected):
    config, _ = PlaybookRunner()._build_run_config(_exec_play(environment), "", "tenant-a")

    assert config.has_environment is expected


@pytest.mark.parametrize("environment", ["- a\n- b", "foo: [bar"])
def test_build_run_config_rejects_play_vars_that_are_not_a_mapping(environment):
    result = PlaybookRunner()._build_run_config(_exec_play(environment), "", "tenant-a")

    assert result.status_code == 400
    assert "Variables" in result.message


def test_run_preflight_fails_fast_on_missing_inventory():
    play = SimpleNamespace(inventory=None, connected_network=None)

    with pytest.raises(PreflightError) as exc_info:
        run_preflight(play, "tenant-a", Fernet.generate_key(), "job-1", vpn_adapter=None)

    assert exc_info.value.status_code == 400
    assert "implicit localhost" in exc_info.value.message


@pytest.mark.cloud_only
def test_run_preflight_maps_vpn_provider_failure_to_502(mocker):
    inventory = SimpleNamespace(
        name="inv-1",
        environment="",
        hosts=[
            SimpleNamespace(
                id=1,
                name="web-1",
                ip="10.0.0.1",
                hostname="",
                environment="",
                credential=None,
            )
        ],
    )
    play = SimpleNamespace(
        inventory=inventory,
        connected_network=SimpleNamespace(name="net-1"),
    )
    mocker.patch(
        "tenant.cloud.services.vpn.backend.build_vpn_attachment",
        side_effect=RuntimeError("tailscale API said 400"),
    )

    with pytest.raises(PreflightError) as exc_info:
        run_preflight(play, "tenant-a", Fernet.generate_key(), "job-1", vpn_adapter=None)

    assert exc_info.value.status_code == 502
    assert "net-1" in exc_info.value.message


def test_build_ansible_command_vpn_wait_is_fail_closed():
    config = AnsibleCommandConfig(
        project_url="https://github.com/acme/repo.git",
        branch="main",
        playbook_path="/site.yml",
        project_dir="repo",
        vpn_wait=True,
        vpn_socks5="127.0.0.1:1055",
    )

    script = PlaybookRunner._build_ansible_command(config)[2]

    assert "trap 'touch /vpn-status/done' EXIT" in script
    assert "/vpn-status/failed" in script
    assert 'ProxyCommand="sh /home/ansible/vpn-proxy.sh %h %p"' in script
    assert "export ANSIBLE_HOST_KEY_CHECKING=False" in script
    # Guard against BusyBox nc (no SOCKS support) with an actionable error
    assert "nc lacks SOCKS support" in script
    # A fresh tunnel can drop the first connection while it warms up.
    assert "export ANSIBLE_SSH_RETRIES=3;" in script


def test_build_ansible_command_retries_ssh_only_on_vpn_runs():
    config = AnsibleCommandConfig(
        project_url="https://github.com/acme/repo.git",
        branch="main",
        playbook_path="/site.yml",
        project_dir="repo",
    )
    assert "ANSIBLE_SSH_RETRIES" not in PlaybookRunner._build_ansible_command(config)[2]


def test_build_ansible_command_keeps_ssh_control_sockets_on_dev_shm():
    """gVisor refuses ControlMaster's socket hard link on emptyDir volumes."""
    config = AnsibleCommandConfig(
        project_url="https://github.com/acme/repo.git",
        branch="main",
        playbook_path="/site.yml",
        project_dir="repo",
    )
    script = PlaybookRunner._build_ansible_command(config)[2]
    assert "ANSIBLE_SSH_CONTROL_PATH_DIR=/dev/shm/ansible-cp" in script


def test_build_ansible_command_enables_pipelining():
    config = AnsibleCommandConfig(
        project_url="https://github.com/acme/repo.git",
        branch="main",
        playbook_path="/site.yml",
        project_dir="repo",
    )
    assert "ANSIBLE_PIPELINING=True" in PlaybookRunner._build_ansible_command(config)[2]


def test_render_vpn_proxy_script_wraps_socks_failures_in_unreachable_message():
    from tenant.services.vpn_proxy import _render_vpn_proxy_script

    script = _render_vpn_proxy_script("127.0.0.1:1055")

    assert 'nc -X 5 -x 127.0.0.1:1055 "$host" "$port"' in script
    assert "Host unreachable through the VPN tunnel" in script
    # stderr only — stdout is the SSH data channel and must stay clean
    assert ">&2" in script

    with pytest.raises(ValueError):
        _render_vpn_proxy_script("127.0.0.1:1055; rm -rf /")


def test_build_socks5_ssh_args_export_rejects_bad_address():
    with pytest.raises(ValueError):
        _build_socks5_ssh_args_export("127.0.0.1:1055; rm -rf /")


def test_compose_run_log_appends_events_only_for_container_source():
    composed = _compose_run_log(
        "[VPN Sidecar — job-1-vpn]\nup\n[/VPN Sidecar]\n\n",
        "PLAY RECAP\n",
        ["[t1] Normal Scheduled: assigned", "[t2] Normal Started: started"],
        "container",
    )

    assert composed.startswith("[VPN Sidecar")
    assert "PLAY RECAP" in composed
    assert "Cluster events:\n[t1] Normal Scheduled: assigned" in composed

    cluster_composed = _compose_run_log("", "cluster text", ["[t1] e"], "cluster")
    assert "Cluster events:" not in cluster_composed


def test_run_returns_not_found_when_play_has_no_project():
    runner = PlaybookRunner()
    play = SimpleNamespace(project=None)

    result = runner.run(play, "fernet-key", "job-1", "tenant-a", "user-1")

    assert result.success is False
    assert result.status_code == 404
    assert result.message == "Missing associated project"


def test_setup_crash_after_resources_created_cleans_them_up(mocker):
    """A crash between creating the run's ConfigMap/Secrets and starting its
    monitor used to leak them — nothing else ever deletes them."""
    from tenant.services import playbook_runner as module

    runner = PlaybookRunner()
    play = SimpleNamespace(project=object(), run_on="auto")
    artifacts = SimpleNamespace(vpn_attachment=None, ssh_key_files=[], vpn_socks5=None)
    mocker.patch.object(runner, "_build_run_config", return_value=(SimpleNamespace(), ""))
    mocker.patch.object(runner, "_resolve_target", return_value=RunTarget("tauto"))
    mocker.patch.object(runner, "_init_kube_manager", return_value=MagicMock())
    mocker.patch.object(module, "run_preflight", return_value=artifacts)
    mocker.patch.object(runner, "_ensure_namespace_and_no_duplicate", return_value=True)
    mocker.patch.object(runner, "_create_job_resources", return_value=True)
    mocker.patch.object(runner, "_build_ansible_command", side_effect=RuntimeError("boom"))
    cleanup = mocker.patch.object(runner, "_cleanup_with_artifacts")
    mocker.patch.object(runner, "_fail_run", return_value="failed")

    assert runner.run(play, "key", "job-1", "tenant-a", "user-1") == "failed"
    cleanup.assert_called_once_with("job-1", "tenant-a", artifacts)


def test_stream_logs_marks_run_failed_on_timeout(mocker, mock_redis):
    runner = PlaybookRunner()
    runner._kube_manager = MagicMock()
    cleanup = mocker.patch.object(runner, "_cleanup_resources")
    persist = mocker.patch("tenant.services.runner_monitor.persist_run_state")
    mocker.patch("tenant.services.runner_monitor.get_redis", return_value=mock_redis)
    mocker.patch("tenant.services.runner_monitor.time.sleep", return_value=None)
    # Start at 0, then past the 5s deadline; log timestamps may read it too.
    mocker.patch(
        "tenant.services.runner_monitor.time.time",
        side_effect=itertools.chain([0], itertools.repeat(6)),
    )
    mock_redis._store["tauto:run_logs:tenant-a:job-1"] = b"existing logs"

    runner._stream_logs("job-1", "tenant-a", None, 5)

    persist.assert_called_once()
    args = persist.call_args.args
    assert args[:2] == ("tenant-a", "job-1")
    assert args[3] == "failed"
    assert "existing logs" in args[2]
    assert "JOB_MAX_EXECUTION_TIME (5s)" in args[2]
    cleanup.assert_called_once_with("job-1", "tenant-a")


def test_monitor_crash_tells_the_user_clearly_and_logs_the_run(mocker, mock_redis):
    """An internal monitor error used to reach the user as a fake "Container
    did not start" cluster error carrying the raw exception text."""
    from structlog.testing import capture_logs

    runner = PlaybookRunner()
    runner._kube_manager = MagicMock()
    runner._kube_manager.get_job_observation.side_effect = RuntimeError("db password=hunter2")
    mocker.patch.object(runner, "_cleanup_resources")
    persist = mocker.patch("tenant.services.runner_monitor.persist_run_state")
    mocker.patch("tenant.services.runner_monitor.get_redis", return_value=mock_redis)
    mocker.patch("tenant.services.runner_monitor.time.sleep", return_value=None)
    mocker.patch("tenant.services.runner_monitor.time.time", side_effect=[0, 1, 2, 3])

    with capture_logs() as logs:
        runner._stream_logs("job-1", "tenant-a", None, 5)

    # One bad poll is tolerated: a healthy run is only failed after several in a row.
    assert runner._kube_manager.get_job_observation.call_count == 3
    assert [e["event"] for e in logs].count("run.monitor_poll_failed") == 2
    user_text = persist.call_args.args[2]
    assert user_text.startswith("[Tauto · ") and "hunter2" not in user_text
    assert "Container did not start" not in user_text
    assert persist.call_args.kwargs["preserve_logs"] is True
    events = {e["event"]: e for e in logs}
    assert events["run.monitor_started"]["timeout_s"] == 5
    assert events["run.monitor_crashed"]["error"] == "db password=hunter2"


def _runner(id, name, enabled=True):
    return SimpleNamespace(id=id, name=name, enabled=enabled)


def test_resolve_kube_client_tauto_uses_shared_base_cluster_resolver(mocker):
    resolver = mocker.patch(
        "tenant.services.runner_cluster.resolve_base_app_cluster_client",
        return_value="base-cluster-client",
    )

    result = PlaybookRunner._resolve_kube_client("tenant-a", RunTarget("tauto"))

    assert result == "base-cluster-client"
    resolver.assert_called_once_with()


def test_resolve_kube_client_uses_the_recorded_runner_even_if_disabled(mocker):
    """A run already on a runner must be monitored/cleaned there, whatever
    the runner's current enabled flag or load."""
    runner = _runner(5, "us", enabled=False)
    mocker.patch("tenant.services.runner_cluster.get_runner", return_value=runner)
    pick = mocker.patch("tenant.services.runner_cluster.get_kubernetes_client_for_tenant")
    build = mocker.patch(
        "tenant.services.runner_cluster.client_for_runner", return_value="us-client"
    )

    assert PlaybookRunner._resolve_kube_client("tenant-a", RunTarget("customer", 5, "us")) == (
        "us-client"
    )
    build.assert_called_once_with(runner)
    pick.assert_not_called()


def test_resolve_kube_client_fails_when_the_recorded_runner_is_gone(mocker):
    mocker.patch("tenant.services.runner_cluster.get_runner", return_value=None)

    with pytest.raises(ValueError, match="Runner 'us' no longer exists"):
        PlaybookRunner._resolve_kube_client("tenant-a", RunTarget("customer", 5, "us"))


def test_persist_run_records_the_runner(mocker):
    from tenant.services import playbook_runner as pr

    session = MagicMock()
    session.merge.return_value = None
    mocker.patch.object(runner_persistence, "session_scope", return_value=_session_ctx(session))
    mocker.patch.object(pr.PlaybookRunner, "_capture_run_snapshots")
    mocker.patch.object(pr.PlaybookRunner, "_write_live_state")

    pr.PlaybookRunner()._persist_run(
        "job-1", "tenant-a", "user-1", SimpleNamespace(), target=RunTarget("customer", 5, "us")
    )

    added_run = session.add.call_args.args[0]
    assert (added_run.execution_target, added_run.runner_id, added_run.runner_name) == (
        "customer",
        5,
        "us",
    )


def test_persist_run_stamps_finished_at_for_definite_setup_failures(mocker):
    """A run created already-failed before any Job was submitted (Kubernetes
    connect / preflight failure — the three call sites that pass
    playbook_started=False) never reaches a Kubernetes Job, so
    persist_run_state's completion path — the only other place finished_at
    gets set — never runs for it. Without a finished_at here it would be
    invisible forever to billing's finished_after() reconciliation query, even
    though it's fully visible on Workspace/Runs pages (workspace/billing
    discrepancy report). playbook_started must land as False (definitely
    never started), not None (unknown)."""
    from tenant.services import playbook_runner as pr

    session = MagicMock()
    # A real relationship assignment (Run.play backref) rejects a bare
    # SimpleNamespace; None is a valid merge result and exercises the same path.
    session.merge.return_value = None
    mocker.patch.object(runner_persistence, "session_scope", return_value=_session_ctx(session))
    mocker.patch.object(pr.PlaybookRunner, "_capture_run_snapshots")
    mocker.patch.object(pr.PlaybookRunner, "_write_live_state")

    runner = pr.PlaybookRunner()
    runner._persist_run(
        "job-1",
        "tenant-a",
        "user-1",
        SimpleNamespace(),
        status="failed",
        message="Preflight failed",
        playbook_started=False,
    )

    added_run = session.add.call_args.args[0]
    assert added_run.status == "failed"
    assert added_run.started_at is None
    assert added_run.finished_at is not None
    assert added_run.playbook_started is False


def test_persist_run_leaves_playbook_started_unknown_for_generic_job_creation_errors(mocker):
    """The generic 'Error during job creation' catch-all wraps everything up to
    and including kube_manager.create_job() — an exception there might fire
    after the Job actually got created, so unlike the three definite-failure
    call sites it does NOT pass playbook_started. finished_at must still be
    stamped (same reconciliation-visibility reasoning), but playbook_started
    must stay None/unknown rather than being guessed at False, matching
    billing_service.playbook_ran's 'unknown stays billable' policy — a
    log-capture failure here must never silently zero an invoice."""
    from tenant.services import playbook_runner as pr

    session = MagicMock()
    session.merge.return_value = None
    mocker.patch.object(runner_persistence, "session_scope", return_value=_session_ctx(session))
    mocker.patch.object(pr.PlaybookRunner, "_capture_run_snapshots")
    mocker.patch.object(pr.PlaybookRunner, "_write_live_state")

    runner = pr.PlaybookRunner()
    runner._persist_run(
        "job-1",
        "tenant-a",
        "user-1",
        SimpleNamespace(),
        status="failed",
        message="Error during job creation: boom",
    )

    added_run = session.add.call_args.args[0]
    assert added_run.status == "failed"
    assert added_run.finished_at is not None
    assert added_run.playbook_started is None


def test_persist_run_leaves_timing_unset_for_running_status(mocker):
    """The successful path (a Job really was submitted) must be untouched by the
    terminal-status fix: started_at is stamped, finished_at/playbook_started stay
    unset until the run actually completes."""
    from tenant.services import playbook_runner as pr

    session = MagicMock()
    session.merge.return_value = None
    mocker.patch.object(runner_persistence, "session_scope", return_value=_session_ctx(session))
    mocker.patch.object(pr.PlaybookRunner, "_capture_run_snapshots")
    mocker.patch.object(pr.PlaybookRunner, "_write_live_state")

    runner = pr.PlaybookRunner()
    runner._persist_run("job-1", "tenant-a", "user-1", SimpleNamespace())

    added_run = session.add.call_args.args[0]
    assert added_run.status == "running"
    assert added_run.started_at is not None
    assert added_run.finished_at is None
    assert added_run.playbook_started is None


@contextmanager
def _session_ctx(session):
    yield session


def _mock_run_session(run):
    query = MagicMock()
    query.options.return_value = query
    query.filter_by.return_value.first.return_value = run
    session = MagicMock()
    session.query.return_value = query
    # has_archive()/ensure_legacy_archive() call session.scalar(...) directly;
    # these tests exercise status-write plumbing on a run with no archived
    # chunks, not the archive path.
    session.scalar.return_value = None
    return session


def test_persist_run_state_never_overwrites_terminal_status(mocker, _no_run_notifications):
    """The UPDATE matches no row when another writer already finalized the run."""

    run = SimpleNamespace(
        id=1,
        status="cancelled",
        stackTrace="final logs",
        started_at=None,
        runnedAt=None,
        name="job-1",
    )
    session = _mock_run_session(run)
    session.query.return_value.filter.return_value.update.return_value = 0
    mocker.patch.object(run_state, "session_scope", return_value=_session_ctx(session))
    live = mocker.patch.object(run_state, "write_live_state")

    run_state.persist_run_state("tenant-a", "job-1", "late logs", "failed")

    live.assert_not_called()
    assert _no_run_notifications == []  # the writer that finalized it already announced it


def test_persist_run_state_writes_conditionally_on_non_terminal_status(
    mocker, _no_run_notifications
):

    run = SimpleNamespace(
        id=1,
        status="running",
        stackTrace="",
        name="job-1",
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        runnedAt=datetime(2026, 1, 1, tzinfo=UTC),
    )
    session = _mock_run_session(run)
    update = session.query.return_value.filter.return_value.update
    update.return_value = 1
    mocker.patch.object(run_state, "session_scope", return_value=_session_ctx(session))
    live = mocker.patch.object(run_state, "write_live_state")

    run_state.persist_run_state("tenant-a", "job-1", "final logs", "succeeded")

    values = update.call_args.args[0]
    assert values["status"] == "succeeded"
    assert values["stackTrace"] == "final logs"
    assert values["finished_at"] is not None
    session.commit.assert_called_once()
    live.assert_called_once()
    assert _no_run_notifications == [("tenant-a", "job-1")]


def test_cancel_marks_run_cancelled_synchronously_and_appends_live_logs(mocker, mock_redis):

    run = SimpleNamespace(
        id=1,
        status="running",
        stackTrace="db logs",
        name="job-1",
        execution_target="tauto",
        started_at=None,
        runnedAt=None,
        finished_at=None,
        duration_seconds=None,
        queue_duration_seconds=None,
    )
    session = _mock_run_session(run)
    update = session.query.return_value.filter.return_value.update
    update.return_value = 1
    mocker.patch.object(runner_cancel, "session_scope", return_value=_session_ctx(session))
    mocker.patch.object(runner_cancel, "get_redis", return_value=mock_redis)
    mocker.patch.object(run_state, "get_redis", return_value=mock_redis)
    mocker.patch.object(runner_cancel, "run_tail", return_value=("db logs", False))
    mocker.patch.object(runner_cancel, "has_archive", return_value=False)
    reservation = mocker.patch("tenant.services.monitor_admission.CLEANUPS.reserve").return_value
    submit = reservation.submit
    mock_redis._store["tauto:run_logs:tenant-a:job-1"] = b"live logs"

    result = PlaybookRunner().cancel("job-1", "tenant-a")

    values = update.call_args.args[0]
    assert values["status"] == "cancelled"
    assert STOP_NOTICE in values["stackTrace"].compile().params.values()
    assert "coalesce" in str(values["stackTrace"])
    assert values["termination_reason"] == "user_cancelled"
    session.commit.assert_called_once()
    assert mock_redis._store["tauto:run_status:tenant-a:job-1"] == b"cancelled"
    assert (
        mock_redis._store["tauto:run_logs:tenant-a:job-1"] == f"live logs\n{STOP_NOTICE}".encode()
    )
    submit.assert_called_once()
    assert result.status == "cancelled"


def test_capture_run_snapshots_includes_connected_network(mocker):
    from tenant.models.ConnectedNetwork import ConnectedNetwork, ConnectedNetworkType
    from tenant.models.Play import Play

    network = ConnectedNetwork(name="net-1", type=ConnectedNetworkType.TAILSCALE, description="")
    network.id = 5
    play = Play(name="play-1", connected_network=network)
    play.id = 1
    run = SimpleNamespace(id=10)
    session = MagicMock()
    mocker.patch("tenant.services.resource_versioning.get_latest_revision", return_value=None)

    PlaybookRunner._capture_run_snapshots(session, run, play)

    snapshots = [call.args[0] for call in session.add.call_args_list]
    network_snapshot = next(s for s in snapshots if s.resource_type == "connected-networks")
    assert network_snapshot.resource_name == "net-1"
    assert network_snapshot.run_id == 10


def test_capture_run_snapshots_skips_network_when_play_has_none(mocker):
    from tenant.models.Play import Play

    play = Play(name="play-1")
    play.id = 1
    run = SimpleNamespace(id=10)
    session = MagicMock()
    mocker.patch("tenant.services.resource_versioning.get_latest_revision", return_value=None)

    PlaybookRunner._capture_run_snapshots(session, run, play)

    snapshots = [call.args[0] for call in session.add.call_args_list]
    assert not any(s.resource_type == "connected-networks" for s in snapshots)


def test_capture_rerun_snapshots_copies_pinned_and_rereads_credentials(mocker):
    """A rerun's provenance must not claim a credential revision it never used."""
    from tenant.models.Credential import Credential
    from tenant.models.RunResourceSnapshot import RunResourceSnapshot
    from tenant.services.rerun_resolver import RerunResolution

    pinned = RunResourceSnapshot(
        run_id=10,
        resource_type="inventories",
        resource_id=3,
        resource_name="inv-1",
        revision=2,
        snapshot='{"name": "inv-1"}',
    )
    credential = Credential(name="ssh-prod", username="deploy")
    credential.id = 7
    run = SimpleNamespace(id=99)
    session = MagicMock()
    # The credential has moved on to revision 5 since the original run.
    mocker.patch("tenant.services.resource_versioning.get_latest_revision", return_value=5)

    PlaybookRunner._capture_rerun_snapshots(
        session,
        run,
        RerunResolution(
            exec_play=SimpleNamespace(),
            pinned_snapshots=[pinned],
            live_credentials=[credential],
        ),
    )

    written = [call.args[0] for call in session.add.call_args_list]
    inventory = next(s for s in written if s.resource_type == "inventories")
    assert (inventory.run_id, inventory.revision) == (99, 2)  # copied forward as-is

    cred = next(s for s in written if s.resource_type == "credentials")
    assert (cred.run_id, cred.revision) == (99, 5)  # re-read at its current revision


# ── billing time for runs killed before the ansible `timer` callback ──────────


def _run_stub(started_at, name="run-x"):
    return SimpleNamespace(started_at=started_at, runnedAt=started_at, name=name)


def test_parse_first_play_timestamp_reads_the_kubernetes_stamp():
    from tenant.services.run_log_parsing import _parse_first_play_timestamp

    logs = (
        "2026-08-01T17:51:19.000000000Z Waiting for VPN sidecar...\n"
        "2026-08-01T17:51:29.305142389Z PLAY [test] ****************************\n"
        "2026-08-01T17:51:46.650474154Z TASK [Goodbye world] *******************\n"
    )
    ts = _parse_first_play_timestamp(logs)
    assert ts == datetime(2026, 8, 1, 17, 51, 29, 305142, tzinfo=UTC)

    # Colour prefix between stamp and banner still resolves to the stamp.
    coloured = "2026-08-01T17:51:29.305142389Z \x1b[0;32mPLAY [db] ***\x1b[0m\n"
    assert _parse_first_play_timestamp(coloured) == datetime(
        2026, 8, 1, 17, 51, 29, 305142, tzinfo=UTC
    )

    # No stamp on the banner line, no PLAY at all, empty, None → nothing to anchor on.
    assert _parse_first_play_timestamp("PLAY [x] ***\n") is None
    assert _parse_first_play_timestamp("2026-08-01T17:51:19.0Z Waiting...\n") is None
    assert _parse_first_play_timestamp("") is None
    assert _parse_first_play_timestamp(None) is None


def test_completion_metadata_bills_a_cancelled_run_from_first_play_to_finish():
    """User stop / timeout kills ansible before the `timer` line prints. The run
    still executed plays for real wall-time, so billing must not skip it: derive
    the playbook duration from the first PLAY banner's log stamp."""
    from tenant.services.run_log_parsing import _completion_metadata

    started = datetime(2026, 8, 1, 17, 51, 0, tzinfo=UTC)
    finished = datetime(2026, 8, 1, 17, 52, 0, tzinfo=UTC)
    logs = (
        "2026-08-01T17:51:10.000000000Z Waiting for VPN sidecar...\n"
        "2026-08-01T17:51:30.000000000Z PLAY [test] ****\n"
        "2026-08-01T17:51:59.000000000Z TASK [long thing] ****\n"
        "[Stopped by user]\n"
    )
    values = _completion_metadata(_run_stub(started), finished, logs)

    assert values["playbook_started"] is True
    # 17:51:30 → 17:52:00, i.e. 30s of play — not the 60s pod lifetime.
    assert values["playbook_duration_seconds"] == 30.0


def test_completion_metadata_prefers_the_timer_line_when_present():
    from tenant.services.run_log_parsing import _completion_metadata

    started = datetime(2026, 8, 1, 17, 51, 0, tzinfo=UTC)
    finished = datetime(2026, 8, 1, 17, 52, 0, tzinfo=UTC)
    logs = (
        "2026-08-01T17:51:30.000000000Z PLAY [test] ****\n"
        "2026-08-01T17:51:42.500000000Z Playbook run took 0 days, 0 hours, 0 minutes, 12 seconds\n"
    )
    values = _completion_metadata(_run_stub(started), finished, logs)
    assert values["playbook_duration_seconds"] == 12.0


def test_completion_metadata_ignores_a_forged_timer_line():
    """A playbook printing its own "Playbook run took 0 ... 1 seconds" cannot
    lower its bill: indented/quoted output never matches, the last line at
    column 0 wins, and the stamped span floors whatever the line claims."""
    from tenant.services.run_log_parsing import _completion_metadata

    started = datetime(2026, 8, 1, 17, 51, 0, tzinfo=UTC)
    finished = datetime(2026, 8, 1, 17, 52, 0, tzinfo=UTC)
    forged = "Playbook run took 0 days, 0 hours, 0 minutes, 1 seconds"
    logs = (
        "2026-08-01T17:51:30.000000000Z PLAY [test] ****\n"
        f'2026-08-01T17:51:31.000000000Z     "msg": "{forged}"\n'
        f"2026-08-01T17:51:32.000000000Z {forged}\n"
        "2026-08-01T17:51:50.000000000Z Playbook run took 0 days, 0 hours, 0 minutes, 20 seconds\n"
    )
    values = _completion_metadata(_run_stub(started), finished, logs)
    assert values["playbook_duration_seconds"] == 20.0

    # Forged line written last (raced after the real one): the span still bills.
    logs += f"2026-08-01T17:51:55.000000000Z {forged}\n"
    values = _completion_metadata(_run_stub(started), finished, logs)
    assert values["playbook_duration_seconds"] == 25.0


def test_completion_metadata_leaves_duration_none_when_no_play_started():
    from tenant.services.run_log_parsing import _completion_metadata

    started = datetime(2026, 8, 1, 17, 51, 0, tzinfo=UTC)
    finished = datetime(2026, 8, 1, 17, 52, 0, tzinfo=UTC)
    logs = (
        "2026-08-01T17:51:10.000000000Z Waiting for VPN sidecar...\n"
        "2026-08-01T17:51:40.000000000Z ERROR! git clone failed\n"
    )
    values = _completion_metadata(_run_stub(started), finished, logs)
    assert values["playbook_started"] is False
    assert values["playbook_duration_seconds"] is None


def test_completion_metadata_leaves_duration_none_when_play_stamp_unavailable():
    """Playbook started but the log source carried no per-line stamp — cannot
    anchor a duration, so stay unbilled rather than guess pod lifetime."""
    from tenant.services.run_log_parsing import _completion_metadata

    started = datetime(2026, 8, 1, 17, 51, 0, tzinfo=UTC)
    finished = datetime(2026, 8, 1, 17, 52, 0, tzinfo=UTC)
    logs = "PLAY [test] ****\nTASK [thing] ****\n[Stopped by user]\n"
    values = _completion_metadata(_run_stub(started), finished, logs)
    assert values["playbook_started"] is True
    assert values["playbook_duration_seconds"] is None


def test_completion_metadata_ignores_backdated_finish_before_first_play():
    """The reconciler backdates finished_at to the deadline; if that lands
    before the first play banner the derived value is non-positive — drop it."""
    from tenant.services.run_log_parsing import _completion_metadata

    started = datetime(2026, 8, 1, 17, 51, 0, tzinfo=UTC)
    finished = datetime(2026, 8, 1, 17, 51, 20, tzinfo=UTC)
    logs = (
        "2026-08-01T17:51:30.000000000Z PLAY [test] ****\n"
        "2026-08-01T17:51:40.000000000Z TASK [thing] ****\n"
    )
    values = _completion_metadata(_run_stub(started), finished, logs)
    assert values["playbook_duration_seconds"] is None


def run_preflight_vault(play):
    return _vault_secrets(play, "tenant-a", "fernet-key")


def test_persist_run_records_launch_overrides_for_reruns(mocker):
    from tenant.services import playbook_runner as pr
    from tenant.services.run_overrides import RunOverrides

    session = MagicMock()
    session.merge.return_value = None
    mocker.patch.object(runner_persistence, "session_scope", return_value=_session_ctx(session))
    mocker.patch.object(pr.PlaybookRunner, "_capture_run_snapshots")
    mocker.patch.object(pr.PlaybookRunner, "_write_live_state")
    runner = pr.PlaybookRunner()
    runner._launch = RunOverrides(limit="web-1", check_mode=True)

    runner._persist_run("job-1", "tenant-a", "user-1", SimpleNamespace())

    stored = session.add.call_args.args[0].launch_overrides
    assert RunOverrides.model_validate_json(stored) == RunOverrides(limit="web-1", check_mode=True)


@pytest.mark.parametrize("check_mode", [True, False])
def test_persist_run_records_check_mode(mocker, check_mode):
    """Drift reports find a check run's baseline by this flag."""
    from tenant.services import playbook_runner as pr

    session = MagicMock()
    session.merge.return_value = None
    mocker.patch.object(runner_persistence, "session_scope", return_value=_session_ctx(session))
    mocker.patch.object(pr.PlaybookRunner, "_capture_run_snapshots")
    mocker.patch.object(pr.PlaybookRunner, "_write_live_state")
    runner = pr.PlaybookRunner()
    if check_mode:
        runner._check_mode = True

    runner._persist_run("job-1", "tenant-a", "user-1", SimpleNamespace())

    assert session.add.call_args.args[0].check_mode is check_mode


def test_build_ansible_command_exports_the_cloned_commit_for_the_callback():
    config = AnsibleCommandConfig(
        project_url="https://github.com/acme/repo.git",
        branch="main",
        playbook_path="/site.yml",
        project_dir="repo",
    )
    script = PlaybookRunner._build_ansible_command(config)[2]

    export = "export TAUTO_SCM_REVISION=$(git -C repo rev-parse HEAD 2>/dev/null || true); "
    assert script.index("clone -b main") < script.index(export) < script.index("ansible-playbook")


@pytest.mark.parametrize(("status", "notified"), [("failed", True), ("running", False)])
def test_persist_run_announces_only_runs_created_already_finished(
    mocker, _no_run_notifications, status, notified
):
    from tenant.services import playbook_runner as pr

    session = MagicMock()
    session.merge.return_value = None
    mocker.patch.object(runner_persistence, "session_scope", return_value=_session_ctx(session))
    mocker.patch.object(pr.PlaybookRunner, "_capture_run_snapshots")
    mocker.patch.object(pr.PlaybookRunner, "_write_live_state")

    pr.PlaybookRunner()._persist_run(
        "job-1", "tenant-a", "user-1", SimpleNamespace(), status=status
    )

    assert _no_run_notifications == ([("tenant-a", "job-1")] if notified else [])
