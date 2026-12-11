"""Kubernetes access for runner Jobs.

``KubernetesManager`` composes the job operations (``k8s_jobs``), events and pod
logs (``k8s_pod_logs``) and run observation (``k8s_observation``). Shared types
live in ``k8s_types`` and are re-exported here.
"""

from collections.abc import Callable

from kubernetes import client

from shared.env import is_community
from shared.observability.logging import get_logger

# from kubernetes import watch
from tenant.models.k8s_jobs import JobsMixin
from tenant.models.k8s_observation import ObservationMixin
from tenant.models.k8s_types import (  # noqa: F401  (re-exported)
    CLUSTER_LOG_BANNER,
    MONITOR_REQUEST_TIMEOUT,
    TERMINAL_TERMINATED_REASONS,
    TERMINAL_WAITING_REASONS,
    JobObservation,
    KubernetesConnectionError,
)

logger = get_logger(__name__)

# Both mirror deployment/kubectl/runner-rbac.yml.
TENANT_NAMESPACE_LABEL = "tauto.io/tenant"
POD_SECURITY_LABEL = "pod-security.kubernetes.io/enforce"
RUNNER_ROLE = "runner-namespaced"


class KubernetesManager(JobsMixin, ObservationMixin):
    def __init__(self, api_client: client.ApiClient | None = None):
        """Initialize KubernetesManager.

        Args:
            api_client: A pre-configured kubernetes ApiClient. When provided,
                this client is used directly (built by the tenant-aware factory
                in ``tenant.services.kubernetes_config``). When None, a default
                client is built from K8S_DEFAULT_* env vars for backwards compat.
        """
        # Set by callers that want a live callback per formatted cluster-event
        # line (see playbook_runner._stream_logs); read defensively below.
        self.event_sink: Callable[[str], None] | None = None
        try:
            if api_client is None:
                # Backwards-compatible: build from default env vars
                from tenant.services.kubernetes_config import (
                    _build_api_client,
                    _get_default_ca_cert,
                    _get_default_host,
                    _get_default_sa_token,
                    _get_default_verify_ssl,
                )

                api_client = _build_api_client(
                    host=_get_default_host(),
                    ca_cert_b64=_get_default_ca_cert(),
                    sa_token=_get_default_sa_token(),
                    verify_ssl=_get_default_verify_ssl(),
                )
            self.v1 = client.CoreV1Api(api_client)
            self.batchv1_api = client.BatchV1Api(api_client)
            self.rbac_api = client.RbacAuthorizationV1Api(api_client)
            self.auth_api = client.AuthenticationV1Api(api_client)
            # Quick connectivity check with a short timeout.
            self.v1.list_namespace(limit=1, _request_timeout=(5, 10))
        except client.ApiException as e:
            raise KubernetesConnectionError(f"Failed to connect to Kubernetes API: {str(e)}") from e
        except Exception as e:
            raise KubernetesConnectionError(
                f"Unexpected error connecting to Kubernetes: {str(e)}"
            ) from e

    def create_namespace(self, namespace: str):
        """
        Create a kubernetes namespace if it does not exist, then bind the runner
        inside it.

        The namespace is labelled ``tauto.io/tenant=true``: cluster policies
        isolate exactly those, and the runner may create no other kind
        (deployment/kubectl/runner-rbac.yml, runner-guard).
        """
        try:
            self.v1.read_namespace(namespace)
            result = (True, "namespace already exist", 200)
        except client.ApiException as e:
            if e.status != 404:
                return False, e.body, e.status
            labels = {TENANT_NAMESPACE_LABEL: "true"}
            # Community runner pods need nothing privileged (no VPN sidecars):
            # the namespace enforces "restricted". The SaaS cluster has its own policy.
            if is_community():
                labels[POD_SECURITY_LABEL] = "restricted"
            ns = client.V1Namespace(metadata=client.V1ObjectMeta(name=namespace, labels=labels))
            try:
                self.v1.create_namespace(ns)
            except client.ApiException as create_error:
                return False, create_error.body, create_error.status
            result = (True, "namespace successfully created", 201)

        self._bind_runner(namespace)
        return result

    def _bind_runner(self, namespace: str) -> None:
        """Grant our own service account ``runner-namespaced`` in *namespace*.

        The runner has no cluster-wide rights on pods, jobs or secrets: this
        RoleBinding is what lets it run there. Also backfills namespaces made
        before the binding existed (it runs on "already exists" too).
        """
        subject = self._own_service_account()
        if subject is None:
            return
        sa_namespace, sa_name = subject
        binding = client.V1RoleBinding(
            metadata=client.V1ObjectMeta(name="runner"),
            role_ref=client.V1RoleRef(
                api_group="rbac.authorization.k8s.io", kind="ClusterRole", name=RUNNER_ROLE
            ),
            subjects=[
                client.RbacV1Subject(kind="ServiceAccount", name=sa_name, namespace=sa_namespace)
            ],
        )
        try:
            self.rbac_api.create_namespaced_role_binding(namespace=namespace, body=binding)
        except client.ApiException as e:
            if e.status == 409:
                return
            if e.status != 403:
                raise
            # A cluster still on the old cluster-wide runner-role cannot bind;
            # that role covers the run. Where the binding is required, the run
            # then fails on its first namespaced call, never silently widens.
            logger.warning("k8s.runner_binding_forbidden", namespace=namespace, reason=e.reason)

    def _own_service_account(self) -> tuple[str, str] | None:
        """(namespace, name) of the service account this client authenticates as."""
        try:
            review = self.auth_api.create_self_subject_review(client.V1SelfSubjectReview())
        except client.ApiException as e:
            logger.warning("k8s.self_subject_review_failed", status=e.status)
            return None
        parts = (review.status.user_info.username or "").split(":")
        if len(parts) == 4 and parts[:2] == ["system", "serviceaccount"]:
            return parts[2], parts[3]
        return None

    def delete_namespace(self, namespace: str):
        try:
            self.v1.delete_namespace(
                namespace, body=client.V1DeleteOptions(propagation_policy="Foreground")
            )
        except client.ApiException as e:
            return False, e.body, e.status

        return True, "namespace successfully deleted", 201

    def create_configmap(self, name, namespace, data):
        """
        Create a ConfigMap in the specified namespace with the given data
        """
        configmap = client.V1ConfigMap(metadata=client.V1ObjectMeta(name=name), data=data)

        try:
            self.v1.create_namespaced_config_map(namespace=namespace, body=configmap)
        except client.ApiException as e:
            return False, e.body, e.status

        return True, "ConfigMap successfully created", 201

    def delete_configmap(self, name, namespace):
        """
        Delete a ConfigMap in the specified namespace
        """
        try:
            self.v1.delete_namespaced_config_map(name=name, namespace=namespace)
        except client.ApiException as e:
            # Treat not-found as already clean (cleanup may run twice).
            if e.status != 404:
                return False, e.body, e.status

        return True, "ConfigMap successfully deleted", 201

    def create_secret(self, name, namespace, string_data):
        """Create an Opaque Secret in the specified namespace."""
        secret = client.V1Secret(
            metadata=client.V1ObjectMeta(name=name),
            type="Opaque",
            string_data=string_data,
        )

        try:
            self.v1.create_namespaced_secret(namespace=namespace, body=secret)
        except client.ApiException as e:
            return False, e.body, e.status

        return True, "Secret successfully created", 201

    def delete_secret(self, name, namespace):
        """Delete a Secret in the specified namespace."""
        try:
            self.v1.delete_namespaced_secret(name=name, namespace=namespace)
        except client.ApiException as e:
            # Treat not-found as already clean.
            if e.status != 404:
                return False, e.body, e.status

        return True, "Secret successfully deleted", 200
