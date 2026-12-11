"""Cloud credential types: which columns hold what, and the env a sync pod gets.

Cloud credentials reuse the existing columns instead of adding one per
provider field:

========  =================  =====================  ===============================
type      ``username``       secret column          ``inputs`` (non-secret)
========  =================  =====================  ===============================
aws       access key ID      ``password``: secret   —
azure     client ID          ``password``: secret   ``tenant``, ``subscription``
gcp       —                  ``key``: service-      ``project``
                             account JSON
vmware    user               ``password``           ``host``, ``validate_certs``
========  =================  =====================  ===============================

The environment variable names are the ones each inventory plugin reads
(amazon.aws, azure.azcollection, google.cloud, community.vmware).
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

from tenant.models.Credential import CredentialType

CLOUD_TYPES = (CredentialType.AWS, CredentialType.AZURE, CredentialType.GCP, CredentialType.VMWARE)

# The sync pod's Secret mount: plugin file, env files, key files.
SOURCE_DIR = "/home/ansible/source"
# Where the sync pod finds the service-account file of a gcp credential.
GCP_KEY_FILE = f"{SOURCE_DIR}/gcp.json"

# us-east-1, eu-west-3, us-gov-west-1, ap-southeast-4: it names the endpoint host.
_AWS_REGION = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d$")
_SAFE_INPUT = re.compile(r"^[A-Za-z0-9._:/\-]*$")


@dataclass(frozen=True)
class CloudFields:
    secrets: tuple[str, ...]
    inputs: tuple[str, ...]  # string settings kept in ``inputs``
    required: tuple[str, ...]  # inputs that must be set


CLOUD_FIELDS: dict[CredentialType, CloudFields] = {
    CredentialType.AWS: CloudFields(("password",), (), ()),
    CredentialType.AZURE: CloudFields(("password",), ("tenant", "subscription"), ("tenant",)),
    CredentialType.GCP: CloudFields(("key",), ("project",), ()),
    CredentialType.VMWARE: CloudFields(("password",), ("host",), ("host",)),
    # Secret stores (tenant/services/credential_secrets.py). Vault: url column,
    # token (or AppRole: role ID in username, secret ID in password).
    CredentialType.HASHICORP_VAULT: CloudFields(
        ("token", "password"), ("namespace", "auth_mount", "kv_mount"), ()
    ),
    CredentialType.AWS_SECRETS_MANAGER: CloudFields(("password",), ("region",), ("region",)),
}


def cloud_inputs(cred_type: CredentialType, values: dict[str, str], validate_certs: bool) -> dict:
    """The ``inputs`` a credential of *cred_type* keeps; ``ValueError`` on a bad value."""
    fields = CLOUD_FIELDS.get(cred_type)
    if fields is None:
        return {}
    inputs: dict = {}
    for name in fields.inputs:
        value = (values.get(name) or "").strip()
        if not _SAFE_INPUT.fullmatch(value):
            raise ValueError(f"Invalid characters in {name}")
        if name == "region" and value and not _AWS_REGION.fullmatch(value):
            raise ValueError("Invalid AWS region")
        if not value and name in fields.required:
            raise ValueError(f"A {cred_type.value} credential needs the {name}")
        if value:
            inputs[name] = value
    if cred_type == CredentialType.VMWARE:
        inputs["validate_certs"] = validate_certs
    return inputs


def cloud_env(credential, decrypt: Callable[[str], str]) -> tuple[dict[str, str], dict[str, str]]:
    """``(env, files)`` for a sync pod: plugin env vars, and files by pod path.

    *decrypt* turns a stored (encrypted) column into plaintext. Every value here
    is secret material or sits next to it: it goes into a Kubernetes Secret,
    never a ConfigMap, and is never logged.
    """
    cred_type = CredentialType(credential.type)
    inputs = credential.inputs or {}

    def secret(field: str) -> str:
        from tenant.services.credential_secrets import secret_value

        return secret_value(credential, field, decrypt)

    if cred_type == CredentialType.AWS:
        env = {
            "AWS_ACCESS_KEY_ID": credential.username,
            "AWS_SECRET_ACCESS_KEY": secret("password"),
        }
        return env, {}
    if cred_type == CredentialType.AZURE:
        env = {
            "AZURE_CLIENT_ID": credential.username,
            "AZURE_SECRET": secret("password"),
            "AZURE_TENANT": inputs.get("tenant", ""),
            "AZURE_SUBSCRIPTION_ID": inputs.get("subscription", ""),
        }
        return {k: v for k, v in env.items() if v}, {}
    if cred_type == CredentialType.GCP:
        env = {"GCP_AUTH_KIND": "serviceaccount", "GCP_SERVICE_ACCOUNT_FILE": GCP_KEY_FILE}
        if inputs.get("project"):
            env["GCP_PROJECT"] = inputs["project"]
        return env, {GCP_KEY_FILE: secret("key")}
    if cred_type == CredentialType.VMWARE:
        env = {
            "VMWARE_HOST": inputs.get("host", ""),
            "VMWARE_USER": credential.username,
            "VMWARE_PASSWORD": secret("password"),
            "VMWARE_VALIDATE_CERTS": "true" if inputs.get("validate_certs", True) else "false",
        }
        return env, {}
    raise ValueError(f"{cred_type.value} is not a cloud credential")
