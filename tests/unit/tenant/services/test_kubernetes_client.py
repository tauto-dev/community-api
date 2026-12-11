from types import SimpleNamespace

import pytest
from kubernetes import client as k8s_client

from tenant.services import kubernetes_config

pytestmark = pytest.mark.unit


def test_get_kubernetes_client_for_tenant_uses_enabled_custom_cluster(mocker):
    cluster = SimpleNamespace(
        enabled=True,
        host="https://custom.example",
        ca_cert="custom-ca",
        service_account_token="custom-token",
        verify_ssl=True,
    )
    builder = mocker.patch.object(kubernetes_config, "_build_api_client", return_value="client")
    mocker.patch.object(kubernetes_config, "enabled_runners", return_value=[cluster])

    result = kubernetes_config.get_kubernetes_client_for_tenant("tenant-a")

    assert result == "client"
    builder.assert_called_once_with(
        host="https://custom.example",
        ca_cert_b64="custom-ca",
        sa_token="custom-token",
        verify_ssl=True,
    )


def test_get_kubernetes_client_for_tenant_uses_in_cluster_when_available(mocker):
    fake_configuration = SimpleNamespace(host="https://kubernetes.default.svc", verify_ssl=True)
    mocker.patch.object(kubernetes_config, "enabled_runners", return_value=[])
    mocker.patch.object(
        kubernetes_config, "_load_in_cluster_config", return_value=fake_configuration
    )
    api_client_cls = mocker.patch.object(k8s_client, "ApiClient", return_value="in-cluster-client")
    builder = mocker.patch.object(kubernetes_config, "_build_api_client")

    result = kubernetes_config.get_kubernetes_client_for_tenant("tenant-a")

    assert result == "in-cluster-client"
    api_client_cls.assert_called_once_with(fake_configuration)
    builder.assert_not_called()


def test_get_kubernetes_client_for_tenant_falls_back_to_env_defaults(mocker):
    builder = mocker.patch.object(
        kubernetes_config, "_build_api_client", return_value="default-client"
    )
    mocker.patch.object(kubernetes_config, "enabled_runners", return_value=[])
    mocker.patch.object(kubernetes_config, "_load_in_cluster_config", return_value=None)
    mocker.patch.object(
        kubernetes_config, "_get_default_host", return_value="https://default.example"
    )
    mocker.patch.object(kubernetes_config, "_get_default_ca_cert", return_value="default-ca")
    mocker.patch.object(kubernetes_config, "_get_default_sa_token", return_value="default-token")
    mocker.patch.object(kubernetes_config, "_get_default_verify_ssl", return_value=False)

    result = kubernetes_config.get_kubernetes_client_for_tenant("tenant-a")

    assert result == "default-client"
    builder.assert_called_once_with(
        host="https://default.example",
        ca_cert_b64="default-ca",
        sa_token="default-token",
        verify_ssl=False,
    )


def test_get_kubernetes_client_for_tenant_raises_without_any_cluster(mocker):
    mocker.patch.object(kubernetes_config, "enabled_runners", return_value=[])
    mocker.patch.object(kubernetes_config, "_load_in_cluster_config", return_value=None)
    mocker.patch.object(kubernetes_config, "_get_default_host", return_value="")

    with pytest.raises(RuntimeError, match="No Kubernetes cluster configured"):
        kubernetes_config.get_kubernetes_client_for_tenant("tenant-a")


def test_get_default_cluster_info_reports_in_cluster_source(mocker):
    fake_configuration = SimpleNamespace(host="https://kubernetes.default.svc", verify_ssl=True)
    mocker.patch.object(
        kubernetes_config, "_load_in_cluster_config", return_value=fake_configuration
    )

    info = kubernetes_config.get_default_cluster_info()

    assert info == {
        "host": "https://kubernetes.default.svc",
        "verify_ssl": True,
        "source": "in-cluster",
    }


def test_resolve_base_app_cluster_client_uses_in_cluster_when_available(mocker):
    fake_configuration = SimpleNamespace(host="https://kubernetes.default.svc", verify_ssl=True)
    mocker.patch.object(
        kubernetes_config, "_load_in_cluster_config", return_value=fake_configuration
    )
    api_client_cls = mocker.patch.object(k8s_client, "ApiClient", return_value="in-cluster-client")
    builder = mocker.patch.object(kubernetes_config, "_build_api_client")

    result = kubernetes_config.resolve_base_app_cluster_client()

    assert result == "in-cluster-client"
    api_client_cls.assert_called_once_with(fake_configuration)
    builder.assert_not_called()


def test_resolve_base_app_cluster_client_falls_back_to_env(mocker):
    builder = mocker.patch.object(
        kubernetes_config, "_build_api_client", return_value="default-client"
    )
    mocker.patch.object(kubernetes_config, "_load_in_cluster_config", return_value=None)
    mocker.patch.object(
        kubernetes_config, "_get_default_host", return_value="https://default.example"
    )
    mocker.patch.object(kubernetes_config, "_get_default_ca_cert", return_value="default-ca")
    mocker.patch.object(kubernetes_config, "_get_default_sa_token", return_value="default-token")
    mocker.patch.object(kubernetes_config, "_get_default_verify_ssl", return_value=False)

    result = kubernetes_config.resolve_base_app_cluster_client()

    assert result == "default-client"
    builder.assert_called_once_with(
        host="https://default.example",
        ca_cert_b64="default-ca",
        sa_token="default-token",
        verify_ssl=False,
    )


def test_resolve_base_app_cluster_client_returns_none_when_unavailable(mocker):
    mocker.patch.object(kubernetes_config, "_load_in_cluster_config", return_value=None)
    mocker.patch.object(kubernetes_config, "_get_default_host", return_value="")

    assert kubernetes_config.resolve_base_app_cluster_client() is None


def test_get_default_cluster_info_reports_env_source(mocker):
    mocker.patch.object(kubernetes_config, "_load_in_cluster_config", return_value=None)
    mocker.patch.object(
        kubernetes_config, "_get_default_host", return_value="https://default.example"
    )
    mocker.patch.object(kubernetes_config, "_get_default_verify_ssl", return_value=True)

    info = kubernetes_config.get_default_cluster_info()

    assert info == {
        "host": "https://default.example",
        "verify_ssl": True,
        "source": "env",
    }
