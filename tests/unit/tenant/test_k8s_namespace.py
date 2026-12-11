"""KubernetesManager.create_namespace labels tenant namespaces and binds the runner.

The runner holds no cluster-wide rights on pods/jobs/secrets
(deployment/kubectl/runner-rbac.yml): each namespace it creates gets a
RoleBinding to ``runner-namespaced`` for the service account it authenticates as.
"""

from types import SimpleNamespace

import pytest
from kubernetes import client

from tenant.models.KubernetesManager import KubernetesManager

pytestmark = pytest.mark.unit


def _manager(*, exists=False, username="system:serviceaccount:tauto:runner", bind_error=None):
    manager = KubernetesManager.__new__(KubernetesManager)
    created, bindings = [], []

    def read_namespace(name):
        if not exists:
            raise client.ApiException(status=404)

    def create_role_binding(namespace, body):
        if bind_error:
            raise bind_error
        bindings.append((namespace, body))

    manager.v1 = SimpleNamespace(
        read_namespace=read_namespace, create_namespace=lambda body: created.append(body)
    )
    manager.rbac_api = SimpleNamespace(create_namespaced_role_binding=create_role_binding)
    manager.auth_api = SimpleNamespace(
        create_self_subject_review=lambda body: SimpleNamespace(
            status=SimpleNamespace(user_info=SimpleNamespace(username=username))
        )
    )
    return manager, created, bindings


def test_new_namespace_is_labelled_and_runner_bound(monkeypatch):
    monkeypatch.setenv("TAUTO_EDITION", "cloud")
    manager, created, bindings = _manager()

    assert manager.create_namespace("acme") == (True, "namespace successfully created", 201)

    assert created[0].metadata.name == "acme"
    assert created[0].metadata.labels == {"tauto.io/tenant": "true"}
    namespace, binding = bindings[0]
    assert namespace == "acme"
    assert binding.role_ref.name == "runner-namespaced"
    assert [(s.kind, s.namespace, s.name) for s in binding.subjects] == [
        ("ServiceAccount", "tauto", "runner")
    ]


def test_community_namespace_enforces_restricted_pod_security(monkeypatch):
    monkeypatch.setenv("TAUTO_EDITION", "community")
    manager, created, _ = _manager()

    manager.create_namespace("acme")

    assert created[0].metadata.labels == {
        "tauto.io/tenant": "true",
        "pod-security.kubernetes.io/enforce": "restricted",
    }


def test_existing_namespace_still_gets_the_binding():
    manager, created, bindings = _manager(exists=True)

    assert manager.create_namespace("acme") == (True, "namespace already exist", 200)
    assert created == []
    assert bindings[0][0] == "acme"


def test_existing_binding_is_fine():
    manager, _, _ = _manager(exists=True, bind_error=client.ApiException(status=409))

    assert manager.create_namespace("acme")[0] is True


def test_cluster_with_the_old_cluster_wide_role_keeps_working():
    # An external runner cluster that has not re-applied runner-rbac.yml
    # cannot create RoleBindings; the old ClusterRole still covers the run.
    manager, _, _ = _manager(bind_error=client.ApiException(status=403))

    assert manager.create_namespace("acme")[0] is True


def test_non_service_account_identity_needs_no_binding():
    manager, _, bindings = _manager(username="kubernetes-admin")

    assert manager.create_namespace("acme")[0] is True
    assert bindings == []


def test_namespace_creation_refused_is_reported():
    manager, _, _ = _manager()

    def refuse(body):
        raise client.ApiException(status=403, reason="Forbidden")

    manager.v1.create_namespace = refuse

    ok, _, status = manager.create_namespace("acme")
    assert (ok, status) == (False, 403)
