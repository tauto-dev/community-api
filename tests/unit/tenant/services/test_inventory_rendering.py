import json
from types import SimpleNamespace

import pytest
import yaml
from cryptography.fernet import Fernet

from tenant.services.inventory_rendering import (
    SSH_KEY_MOUNT_DIR,
    HostConnectionVars,
    HostCredentialError,
    InventoryPayload,
    InventoryRenderError,
    _parse_yaml_env,
    build_inventory_artifacts,
)

pytestmark = pytest.mark.unit


def _host(**overrides):
    base = {
        "id": 1,
        "name": "web-1",
        "ip": "10.0.0.10",
        "hostname": "server.local",
        "environment": "",
        "credential": SimpleNamespace(
            name="cred-1",
            username="ubuntu",
            password="ssh-pass",
            root_password="sudo-pass",
            key="",
        ),
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_parse_yaml_env_keeps_native_yaml_types():
    parsed = _parse_yaml_env("""
region: eu-west-1
replicas: 3
features:
  canary: true
ports:
  - 80
  - 443
""")

    assert parsed == {
        "region": "eu-west-1",
        "replicas": 3,
        "features": {"canary": True},
        "ports": [80, 443],
    }


def test_parse_yaml_env_returns_empty_dict_for_invalid_yaml():
    assert _parse_yaml_env("foo: [bar") == {}
    assert _parse_yaml_env("- not\n- a mapping") == {}


def test_host_line_uses_address_alias_and_explicit_ansible_host():
    host = _host(environment="ansible_port: 2222")

    rendered = HostConnectionVars.from_host(host)

    assert rendered.to_inventory_host() == {
        "10.0.0.10": {
            "ansible_host": "10.0.0.10",
            "ansible_connection": "ssh",
            "ansible_user": "ubuntu",
            "ansible_password": "ssh-pass",
            "ansible_become_password": "sudo-pass",
            "ansible_port": 2222,
        }
    }


def test_ipv6_host_renders_bare_address():
    host = _host(name="v6-box", ip="2001:db8::1", hostname="")

    rendered = HostConnectionVars.from_host(host)

    # Bare IPv6 alias, no bracket/port ambiguity, so inventory_hostname stays
    # equal to Host.ip and host-fact matching keeps working.
    assert rendered.alias == "2001:db8::1"
    assert rendered.to_inventory_host()["2001:db8::1"]["ansible_host"] == "2001:db8::1"


def test_build_inventory_artifacts_accepts_ipv6_host():
    inventory = SimpleNamespace(
        name="inv-v6",
        environment="",
        hosts=[_host(name="v6-box", ip="2001:db8::dead:beef", hostname="")],
    )

    artifacts = build_inventory_artifacts(inventory, None)

    hosts = json.loads(artifacts.json)["all"]["hosts"]
    assert hosts["2001:db8::dead:beef"]["ansible_host"] == "2001:db8::dead:beef"


def test_host_named_localhost_is_aliased_by_its_address():
    host = _host(name="localhost", ip="203.0.113.5", hostname="203.0.113.5")

    rendered = HostConnectionVars.from_host(host).to_inventory_host()

    assert rendered["203.0.113.5"]["ansible_host"] == "203.0.113.5"
    assert rendered["203.0.113.5"]["ansible_connection"] == "ssh"


def test_host_without_address_falls_back_to_name_alias():
    host = _host(ip="", hostname="")

    assert HostConnectionVars.from_host(host).alias == "web-1"


def test_empty_credential_values_are_omitted():
    host = _host(
        credential=SimpleNamespace(
            name="cred-1", username="ubuntu", password="", root_password="", key=""
        )
    )

    conn_vars = HostConnectionVars.from_host(host).connection_vars()

    assert "ansible_password" not in conn_vars
    assert "ansible_become_password" not in conn_vars
    assert conn_vars["ansible_user"] == "ubuntu"


def test_from_host_decrypts_credentials_and_emits_key_file():
    fernet = Fernet(Fernet.generate_key())
    host = _host(
        id=7,
        credential=SimpleNamespace(
            name="cred-1",
            username="ubuntu",
            password=fernet.encrypt(b"plain-pass").decode(),
            root_password="",
            key=fernet.encrypt(b"PRIVATE-KEY-PEM").decode(),
        ),
    )

    rendered = HostConnectionVars.from_host(
        host, decrypt=lambda c: fernet.decrypt(c.encode()).decode()
    )

    assert rendered.ansible_password == "plain-pass"
    assert rendered.ssh_private_key == "PRIVATE-KEY-PEM"
    assert (
        rendered.connection_vars()["ansible_ssh_private_key_file"]
        == f"{SSH_KEY_MOUNT_DIR}/host-7.key"
    )


def test_from_host_wraps_invalid_token_in_host_credential_error():
    wrong_key = Fernet(Fernet.generate_key())
    host = _host(
        credential=SimpleNamespace(
            name="cred-1",
            username="ubuntu",
            password=Fernet(Fernet.generate_key()).encrypt(b"x").decode(),
            root_password="",
            key="",
        )
    )

    with pytest.raises(HostCredentialError, match="cred-1"):
        HostConnectionVars.from_host(host, decrypt=lambda c: wrong_key.decrypt(c.encode()).decode())


def test_inventory_payload_renders_json_with_group_vars():
    inventory = SimpleNamespace(
        environment="ansible_python_interpreter: /usr/bin/python3",
        hosts=[
            _host(id=1, name="web-1", ip="10.0.0.11", environment="tier: web"),
            _host(
                id=2,
                name="db-1",
                ip="",
                hostname="db-1.internal",
                environment="tier: db",
                credential=SimpleNamespace(
                    name="cred-db",
                    username="postgres",
                    password="pass2",
                    root_password="root2",
                    key="",
                ),
            ),
        ],
    )

    payload = InventoryPayload.from_inventory(inventory)
    json_output = json.loads(payload.to_json())

    assert json_output["all"]["hosts"]["10.0.0.11"]["ansible_host"] == "10.0.0.11"
    assert json_output["all"]["hosts"]["db-1.internal"]["tier"] == "db"
    assert json_output["all"]["vars"] == {"ansible_python_interpreter": "/usr/bin/python3"}


def test_build_inventory_artifacts_rejects_missing_inventory_and_empty_hosts():
    with pytest.raises(InventoryRenderError, match="no inventory bound"):
        build_inventory_artifacts(None, None)

    with pytest.raises(InventoryRenderError, match="has no hosts"):
        build_inventory_artifacts(SimpleNamespace(name="empty", hosts=[], environment=""), None)


def test_build_inventory_artifacts_rejects_host_without_address():
    inventory = SimpleNamespace(
        name="inv-1",
        environment="",
        hosts=[_host(name="ghost", ip="", hostname="")],
    )

    with pytest.raises(InventoryRenderError, match="neither an IP nor a hostname"):
        build_inventory_artifacts(inventory, None)


def test_build_inventory_artifacts_collects_ssh_keys():
    fernet = Fernet(Fernet.generate_key())
    inventory = SimpleNamespace(
        name="inv-1",
        environment="",
        hosts=[
            _host(
                id=3,
                credential=SimpleNamespace(
                    name="cred-1",
                    username="u",
                    password="",
                    root_password="",
                    key=fernet.encrypt(b"KEY-PEM").decode(),
                ),
            )
        ],
    )

    artifacts = build_inventory_artifacts(inventory, lambda c: fernet.decrypt(c.encode()).decode())

    assert artifacts.ssh_key_files == {"host-3.key": "KEY-PEM"}
    assert json.loads(artifacts.json)["all"]["hosts"]["10.0.0.10"]["ansible_host"] == "10.0.0.10"


def test_vars_at_every_level_reach_ansible_with_their_yaml_types():
    """Host vars with spaces, lists and dicts used to break the INI host line."""
    inventory = SimpleNamespace(
        name="inv-1",
        environment="who: inventory\napp:\n  replicas: 2\ngreeting: hi there",
        hosts=[
            _host(
                environment=(
                    "who: host\nmsg: hello world\nusers: [a, b]\ncfg:\n  k: v\nflag: true\n"
                    "released: 2024-01-02"
                )
            )
        ],
    )

    rendered = yaml.safe_load(build_inventory_artifacts(inventory, None).json)

    group_vars = rendered["all"]["vars"]
    host_vars = rendered["all"]["hosts"]["10.0.0.10"]
    assert group_vars == {"who": "inventory", "app": {"replicas": 2}, "greeting": "hi there"}
    assert host_vars["who"] == "host"  # host vars beat inventory vars in Ansible
    assert host_vars["msg"] == "hello world"
    assert host_vars["users"] == ["a", "b"]
    assert host_vars["cfg"] == {"k": "v"}
    assert host_vars["flag"] is True
    assert host_vars["released"] == "2024-01-02"


def test_limit_accepts_tauto_host_names():
    from tenant.services.inventory_rendering import resolve_limit

    inventory = SimpleNamespace(
        name="inv",
        environment="",
        groups="web:\n  hosts: [web-1]\ndb:\n  hosts: [db]\n",
        known_hosts="",
        hosts=[
            _host(),
            _host(id=2, name="db", ip="10.0.0.20", credential=None),
            _host(id=3, name="10.0.0.30", ip="10.0.0.30", credential=None),
        ],
    )
    aliases = build_inventory_artifacts(inventory, None).host_aliases

    # Only a name that differs from its alias and is not a group is mapped.
    assert aliases == {"web-1": "10.0.0.10"}
    assert resolve_limit("web-1, 10.0.0.20,web,unknown", aliases) == (
        "10.0.0.10,10.0.0.20,web,unknown"
    )
    assert resolve_limit("", aliases) == ""
