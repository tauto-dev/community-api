"""Run pods execute customer playbooks: the main container gets no way to root
and no writable image filesystem (enforced again by tenant-pod-security.yaml)."""

from types import SimpleNamespace

import pytest

from tenant.models.KubernetesManager import KubernetesManager

pytestmark = pytest.mark.unit


def _created_job(**kwargs):
    manager = KubernetesManager.__new__(KubernetesManager)
    created = []
    manager.batchv1_api = SimpleNamespace(
        create_namespaced_job=lambda namespace, body: created.append(body)
    )
    volumes = [
        {
            "name": "env-volume",
            "configmap_name": "job-1-env",
            "mount_path": "/home/ansible/env/env.yml",
            "sub_path": "env.yml",
        }
    ]
    ok, _, _ = manager.create_job("job-1", "tenant-a", "img", ["sh"], "Never", volumes, **kwargs)
    assert ok
    return created[0]["spec"]["template"]["spec"]


def test_main_container_is_non_root_with_read_only_rootfs():
    pod = _created_job()
    sc = pod["containers"][0]["securityContext"]
    assert sc["readOnlyRootFilesystem"] is True
    assert sc["allowPrivilegeEscalation"] is False
    assert (sc["runAsUser"], sc["runAsGroup"], sc["runAsNonRoot"]) == (1000, 1000, True)
    assert sc["capabilities"] == {"drop": ["ALL"]}


def test_writable_paths_are_size_limited_empty_dirs_mounted_first():
    pod = _created_job()
    mounts = [(m.name, m.mount_path) for m in pod["containers"][0]["volumeMounts"]]
    # Parents before the subPath mounts that land inside them.
    assert mounts[:2] == [("home", "/home/ansible"), ("tmp", "/tmp")]
    assert ("env-volume", "/home/ansible/env/env.yml") in mounts
    empty = {v.name: v.empty_dir.size_limit for v in pod["volumes"] if v.empty_dir}
    assert empty == {"home": "1Gi", "tmp": "1Gi"}


def test_runtime_class_is_set_only_when_given():
    plain, sandboxed = _created_job(), _created_job(runtime_class="gvisor")
    assert "runtimeClassName" not in plain
    assert "resources" not in plain["containers"][0]
    assert sandboxed["runtimeClassName"] == "gvisor"
    assert sandboxed["containers"][0]["resources"] == {
        "requests": {"cpu": "100m"},
        "limits": {"cpu": "2"},
    }


@pytest.mark.parametrize(
    ("env", "target", "vpn", "expected"),
    [
        ("gvisor", "tauto", None, "gvisor"),
        ("gvisor", "tauto", True, "gvisor"),
        ("gvisor", "tauto", False, None),  # sidecar gVisor cannot run: runc
        ("gvisor", "runner", None, None),  # customer cluster may lack the class
        ("", "tauto", None, None),
    ],
)
def test_runner_runtime_class(monkeypatch, env, target, vpn, expected):
    from tenant.services.run_runtime import runner_runtime_class

    monkeypatch.setenv("RUNNER_RUNTIME_CLASS", env)
    attachment = None if vpn is None else SimpleNamespace(gvisor_compatible=vpn)
    assert runner_runtime_class(target, attachment) == expected
