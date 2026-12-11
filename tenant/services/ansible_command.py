"""The shell command and volume mounts of a runner Job's main container."""

import shlex

from tenant.services.inventory_rendering import SSH_KEY_MOUNT_DIR, resolve_limit
from tenant.services.runner_types import AnsibleCommandConfig
from tenant.services.vpn_proxy import VPN_PROXY_SCRIPT_PATH, _build_socks5_ssh_args_export

# Git credential store: the secret is mounted read-only at GIT_CRED_SRC, then
# copied to the writable GIT_CRED_FILE so git's `store` helper can update it.
GIT_CRED_SRC = "/home/ansible/.git-credentials-src"
GIT_CRED_FILE = "/home/ansible/.git-credentials"

# ansible-vault password file (Secret, 0440) for plays with a vault credential.
# Secret files are owned by root: 0440 + the pod's fsGroup 1000 lets the run
# user read them, and ssh accepts a key it does not own being group-readable.
SECRET_FILE_MODE = 0o440
VAULT_PASS_DIR = "/home/ansible/vault"
GALAXY_TOKEN_DIR = "/home/ansible/galaxy"
# Survey answers ({job}-survey Secret), given last with -e so they win.
SURVEY_DIR = "/home/ansible/survey"
SURVEY_FILE = "survey.yml"
GALAXY_TOKEN_FILE = f"{GALAXY_TOKEN_DIR}/token"


def vault_pass_key(index: int) -> str:
    """Key of the *index*-th vault password in the run's vault secret."""
    return f"vault-pass-{index}"


def vault_pass_file(index: int) -> str:
    return f"{VAULT_PASS_DIR}/{vault_pass_key(index)}"


def vpn_wait_command() -> str:
    """Shell that waits for the VPN sidecar's tunnel; shared by play and sync pods.

    Fail-closed gate: the sidecar touches /vpn-status/ready only when the
    tunnel is up and writes /vpn-status/failed otherwise. The EXIT trap tells
    the sidecar to shut down so the Job can reach a terminal state.
    """
    timeout = "${VPN_READY_TIMEOUT_SECONDS:-60}"
    return (
        "trap 'touch /vpn-status/done' EXIT; "
        "t=0; until [ -f /vpn-status/ready ]; do "
        'if [ -f /vpn-status/failed ]; then echo "VPN sidecar failed: $(cat /vpn-status/failed)"; exit 1; fi; '
        f"[ $t -ge {timeout} ] && echo 'VPN sidecar timed out waiting for readiness' && exit 1; "
        "sleep 2; t=$((t+2)); done; "
    )


class AnsibleCommandMixin:
    @staticmethod
    def _get_configmap_volumes(
        job_name: str,
        has_git_auth: bool,
        has_ssh_keys: bool = False,
        has_vpn_proxy: bool = False,
        has_vault: bool = False,
        has_galaxy_token: bool = False,
        has_launch_vars: bool = False,
        has_survey: bool = False,
    ) -> list[dict[str, str | int]]:
        """Return volume mount definitions for job ConfigMaps/Secrets."""
        volumes: list[dict[str, str | int]] = [
            {
                "name": "env-volume",
                "configmap_name": f"{job_name}-env",
                "mount_path": "/home/ansible/env/env.yml",
                "sub_path": "env.yml",
                "source_type": "configmap",
            },
            {
                "name": "inventory-volume",
                "secret_name": f"{job_name}-inventory",
                "mount_path": "/home/ansible/inventory/inventory.json",
                "sub_path": "inventory.json",
                "source_type": "secret",
            },
        ]

        if has_launch_vars:
            # Same env ConfigMap, distinct volume name (as for the VPN proxy below).
            volumes.append(
                {
                    "name": "launch-vars-volume",
                    "configmap_name": f"{job_name}-env",
                    "mount_path": "/home/ansible/env/launch.yml",
                    "sub_path": "launch.yml",
                    "source_type": "configmap",
                }
            )

        if has_vpn_proxy:
            # Same env ConfigMap, distinct volume name (a pod rejects duplicate
            # volume names). Invoked via `sh <path>` so no exec bit is needed.
            volumes.append(
                {
                    "name": "vpn-proxy-volume",
                    "configmap_name": f"{job_name}-env",
                    "mount_path": VPN_PROXY_SCRIPT_PATH,
                    "sub_path": "vpn-proxy.sh",
                    "source_type": "configmap",
                }
            )

        if has_ssh_keys:
            # Whole-secret mount, readable through fsGroup (see SECRET_FILE_MODE).
            volumes.append(
                {
                    "name": "ssh-keys-volume",
                    "secret_name": f"{job_name}-ssh-keys",
                    "mount_path": SSH_KEY_MOUNT_DIR,
                    "source_type": "secret",
                    "default_mode": SECRET_FILE_MODE,
                }
            )

        if has_vault:
            volumes.append(
                {
                    "name": "vault-volume",
                    "secret_name": f"{job_name}-vault",
                    "mount_path": VAULT_PASS_DIR,
                    "source_type": "secret",
                    "default_mode": SECRET_FILE_MODE,
                }
            )

        if has_galaxy_token:
            volumes.append(
                {
                    "name": "galaxy-volume",
                    "secret_name": f"{job_name}-galaxy",
                    "mount_path": GALAXY_TOKEN_DIR,
                    "source_type": "secret",
                    "default_mode": SECRET_FILE_MODE,
                }
            )

        if has_survey:
            volumes.append(
                {
                    "name": "survey-volume",
                    "secret_name": f"{job_name}-survey",
                    "mount_path": SURVEY_DIR,
                    "source_type": "secret",
                    "default_mode": SECRET_FILE_MODE,
                }
            )

        if has_git_auth:
            # Mounted read-only (K8s secret volumes always are); the command copies
            # this to a writable file so git's credential store can update it.
            volumes.append(
                {
                    "name": "git-auth-volume",
                    "secret_name": f"{job_name}-git-auth",
                    "mount_path": GIT_CRED_SRC,
                    "sub_path": ".git-credentials",
                    "source_type": "secret",
                }
            )

        return volumes

    def _command_and_volumes(
        self, job_name: str, config: AnsibleCommandConfig, artifacts
    ) -> tuple[list[str], list[dict[str, str | int]]]:
        """The main container's command and volumes, once preflight has built the artifacts."""
        config.vault_ids = [vault_id for vault_id, _ in artifacts.vault_secrets]
        config.galaxy_url = artifacts.galaxy_url
        config.galaxy_auth_url = artifacts.galaxy_auth_url
        config.has_galaxy_token = bool(artifacts.galaxy_token)
        config.limit = resolve_limit(config.limit, artifacts.host_aliases)
        volumes = self._get_configmap_volumes(
            job_name,
            config.has_git_auth,
            bool(artifacts.ssh_key_files),
            bool(artifacts.vpn_socks5),
            has_vault=config.has_vault,
            has_galaxy_token=config.has_galaxy_token,
            has_launch_vars=config.has_launch_vars,
            has_survey=config.has_survey,
        )
        return self._build_ansible_command(config), volumes

    @staticmethod
    def _build_ansible_command(config: AnsibleCommandConfig) -> list[str]:
        """
        Build the full shell command for the Kubernetes container.

        Constructs a proper ansible-playbook invocation with all supported
        options: verbosity, check mode, diff, tags, limit, forks, become,
        timeout, and extra vars.
        """
        clone_args = ["git"]
        if config.has_git_auth:
            clone_args.extend(["-c", f"credential.helper=store --file={GIT_CRED_FILE}"])
        # "--": the URL and directory can never be read as git options.
        clone_args.extend(
            ["clone", "-b", config.branch, "--", config.project_url, config.project_dir]
        )

        # Build ansible-playbook arguments
        args = ["ansible-playbook"]

        # Inventory (always required)
        args.extend(["-i", "inventory/inventory.json"])

        # Extra vars from environment
        if config.has_environment:
            args.extend(["-e", "@env/env.yml"])
        # Launch-time extra vars: given after the play's, so they win
        if config.has_launch_vars:
            args.extend(["-e", "@env/launch.yml"])
        # Survey answers last: they win over every other extra var
        if config.has_survey:
            args.extend(["-e", f"@survey/{SURVEY_FILE}"])

        # Verbosity (-v through -vvvv)
        if config.verbosity and 1 <= config.verbosity <= 4:
            args.append(f"-{'v' * config.verbosity}")

        # Check mode (dry run)
        if config.check_mode:
            args.append("--check")

        # Diff mode (show changes)
        if config.diff_mode:
            args.append("--diff")

        # Tags filter
        if config.tags:
            args.extend(["--tags", config.tags])

        # Skip tags filter
        if config.skip_tags:
            args.extend(["--skip-tags", config.skip_tags])

        # Host limit
        if config.limit:
            args.extend(["--limit", config.limit])

        # Parallel forks
        if config.forks and config.forks != 5:
            args.extend(["--forks", str(config.forks)])

        # Privilege escalation
        if config.become:
            args.append("--become")

        # Connection timeout
        if config.connection_timeout and config.connection_timeout != 30:
            args.extend(["--timeout", str(config.connection_timeout)])

        # ansible-vault passwords (labelled when the credential sets a vault ID)
        for index, vault_id in enumerate(config.vault_ids):
            if vault_id:
                args.extend(["--vault-id", f"{vault_id}@{vault_pass_file(index)}"])
            else:
                args.extend(["--vault-password-file", vault_pass_file(index)])

        # Playbook path (must be last)
        args.append(f"{config.project_dir}{config.playbook_path}")

        clone_cmd = shlex.join(clone_args)
        if config.commit:
            # The pushed commit, not the branch head a later push may have moved.
            clone_cmd += "; " + shlex.join(
                ["git", "-C", config.project_dir, "checkout", "--detach", config.commit]
            )
        ansible_cmd = shlex.join(args)

        # Same requirement files AWX installs before a run. ansible-galaxy writes
        # to ~/.ansible/{collections,roles}: the writable home emptyDir, already on
        # Ansible's default search paths. Billing is unaffected: it counts the
        # playbook's own time (timer callback), not the install.
        # The commit actually cloned, read back by the tauto_facts callback.
        revision_cmd = (
            f"export TAUTO_SCM_REVISION=$(git -C {shlex.quote(config.project_dir)} "
            "rev-parse HEAD 2>/dev/null || true); "
        )
        # A project's Galaxy credential replaces public Galaxy for the install
        # (customers whose runner has no internet use their Automation Hub).
        # The token is set on each ansible-galaxy command only, never exported,
        # so the playbook's tasks cannot read it from the environment.
        galaxy_env = ""
        if config.galaxy_url:
            galaxy_env = (
                "ANSIBLE_GALAXY_SERVER_LIST=hub "
                f"ANSIBLE_GALAXY_SERVER_HUB_URL={shlex.quote(config.galaxy_url)} "
            )
            if config.galaxy_auth_url:
                galaxy_env += (
                    f"ANSIBLE_GALAXY_SERVER_HUB_AUTH_URL={shlex.quote(config.galaxy_auth_url)} "
                )
            if config.has_galaxy_token:
                galaxy_env += (
                    f'ANSIBLE_GALAXY_SERVER_HUB_TOKEN="$(cat {shlex.quote(GALAXY_TOKEN_FILE)})" '
                )
        install_cmd = "".join(
            f"if [ -f {shlex.quote(path)} ]; then {galaxy_env}{galaxy} -r {shlex.quote(path)}; fi; "
            for path, galaxy in (
                (
                    f"{config.project_dir}/collections/requirements.yml",
                    "ansible-galaxy collection install",
                ),
                (f"{config.project_dir}/roles/requirements.yml", "ansible-galaxy role install"),
                (f"{config.project_dir}/requirements.yml", "ansible-galaxy install"),
            )
        )

        # The git-auth secret is mounted read-only; copy it to a writable file so
        # git's credential store can update it (avoids "unable to write credential
        # store: Resource busy").
        prep = (
            f"install -m 600 {shlex.quote(GIT_CRED_SRC)} {shlex.quote(GIT_CRED_FILE)}; "
            if config.has_git_auth
            else ""
        )

        # First line of every run log: the Ansible version actually present in
        # the runner image, so users always see what executed their playbook.
        banner = 'echo "Runner: $(ansible --version | head -n1)"; '

        # Fresh runner pods have an empty known_hosts; without this every SSH
        # connection fails host-key verification on first contact.
        # ANSIBLE_CALLBACKS_ENABLED=timer prints the playbook's own wall-time
        # at the end of its run — the only reliable way to bill pure playbook
        # execution instead of pod lifetime (VPN wait + git clone included).
        # tauto_facts (shipped at ANSIBLE_CALLBACK_PLUGINS in the runner image)
        # prints one TAUTO_HOST_FACTS line per host when gather_facts ran;
        # tenant.services.host_facts parses it back out of the run log. Harmless
        # no-op when the image predates the plugin or the playbook skips facts.
        # SSH ControlMaster hard-links its socket into place; gVisor only
        # allows that on its in-sandbox tmpfs (/dev/shm), not on the emptyDir
        # volumes the read-only pod writes to, so every SSH connection would
        # fail. /dev/shm works under runc too.
        # Pipelining runs each task in one SSH exec instead of four or five
        # (temp dir, copy, chmod, run, cleanup): every process the run starts
        # is costly under gVisor. A host whose sudoers has `requiretty` opts
        # out with the host var `ansible_pipelining: false`.
        env_exports = (
            "export ANSIBLE_HOST_KEY_CHECKING=False ANSIBLE_PIPELINING=True "
            "ANSIBLE_CALLBACKS_ENABLED=timer,tauto_facts "
            "ANSIBLE_CALLBACK_PLUGINS=/opt/ansible-plugins/callback "
            "ANSIBLE_SSH_CONTROL_PATH_DIR=/dev/shm/ansible-cp; "
        )
        if config.vpn_wait:
            # A fresh tunnel can drop the first connection while it warms up:
            # Tailscale sends its first handshake via a relay and, if that is
            # slow or blocked, only retries over the direct path after 5s,
            # past the SOCKS5 dial deadline. Retrying connection failures
            # (ssh exit 255; Ansible backs off between tries) rides that out;
            # a host that is really down fails a few seconds later than before.
            env_exports += "export ANSIBLE_SSH_RETRIES=3; "
        if config.vpn_socks5:
            env_exports += _build_socks5_ssh_args_export(config.vpn_socks5)

        if config.vpn_wait:
            vpn_wait_cmd = vpn_wait_command()
            script = f"set -eu; {banner}{vpn_wait_cmd}{env_exports}{prep}{clone_cmd}; {revision_cmd}{install_cmd}{ansible_cmd}"
        else:
            script = f"set -eu; {banner}{env_exports}{prep}{clone_cmd}; {revision_cmd}{install_cmd}{ansible_cmd}"

        return ["/bin/sh", "-c", script]
