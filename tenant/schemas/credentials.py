"""Credential response schemas.

Secret columns are never serialized: routes read only the non-secret fields
and report each secret as ``MASKED_VALUE`` (set) or ``""`` (unset).
"""

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

from shared.web.schemas import EntityOut
from tenant.models.Credential import CredentialType

MASKED_VALUE = "••••••••"
SECRET_FIELDS = ("password", "root_password", "key", "token")


def _max_bytes(limit: int) -> AfterValidator:
    """Fernet pads bytes, not characters: "é" is one character but two bytes."""

    def check(value: str) -> str:
        if len(value.encode()) > limit:
            raise ValueError(f"must be at most {limit} bytes (UTF-8)")
        return value

    return AfterValidator(check)


class CredentialForm(BaseModel):
    """Posted as ``application/x-www-form-urlencoded`` on create and update.

    Secrets are Fernet-encrypted into String(n) columns, so their plaintext bound is
    the longest value, in UTF-8 bytes, whose token still fits: 256 -> 127,
    512 -> 319. ``key`` is a
    Text column (a 4096-bit RSA key is about 3.2 KB); 16384 is a sanity bound.
    """

    description: str = Field("", max_length=1024)
    username: str = Field("", max_length=64)
    password: Annotated[str, _max_bytes(127)] = ""
    root_password: Annotated[str, _max_bytes(127)] = ""
    key: str = Field("", max_length=16384)
    token: Annotated[str, _max_bytes(319)] = ""
    # Galaxy server URL (type "galaxy"), e.g. https://hub.example.com/api/galaxy/
    url: str = Field("", max_length=512, pattern=r"^(https://\S+)?$")
    # SSO token URL (type "galaxy"), only for Red Hat's hosted Automation Hub
    auth_url: str = Field("", max_length=512, pattern=r"^(https://\S+)?$")
    # Cloud settings (types aws/azure/gcp/vmware), kept in ``inputs``; see
    # ``tenant/services/cloud_credentials.py``.
    tenant: str = Field("", max_length=128)
    subscription: str = Field("", max_length=128)
    project: str = Field("", max_length=128)
    host: str = Field("", max_length=255)
    validate_certs: bool = True
    # Secret store settings (types hashicorp_vault / aws_secrets_manager), in ``inputs``.
    namespace: str = Field("", max_length=128, description="Vault Enterprise / OpenBao namespace")
    auth_mount: str = Field("", max_length=128, description='AppRole mount, default "approle"')
    kv_mount: str = Field("", max_length=128, description='KV v2 mount, default "secret"')
    region: str = Field("", max_length=32, description="AWS region of the secrets")
    # JSON list of {field, source, path, key, version}: secret fields read from a
    # store when a run starts. Absent keeps the current ones; "[]" clears them.
    input_sources: str | None = Field(None, max_length=8192)


class CredentialCreateForm(CredentialForm):
    name: str = Field(..., min_length=1, max_length=64)
    type: Literal[
        "server",
        "git",
        "vault",
        "galaxy",
        "aws",
        "azure",
        "gcp",
        "vmware",
        "hashicorp_vault",
        "aws_secrets_manager",
    ] = "server"


class CredentialUpdateForm(CredentialForm):
    name: str | None = Field(None, max_length=64)
    # "" keeps the current type.
    type: Literal[
        "",
        "server",
        "git",
        "vault",
        "galaxy",
        "aws",
        "azure",
        "gcp",
        "vmware",
        "hashicorp_vault",
        "aws_secrets_manager",
    ] = ""


class CredentialSummary(EntityOut):
    """Credential row as returned by the list endpoint."""

    type: CredentialType
    username: str = ""
    url: str = ""
    auth_url: str = ""
    inputs: dict = {}
    # {field, source, path, key, version} per field read from a secret store
    input_sources: list[dict] = []


class CredentialOut(CredentialSummary):
    """Credential as returned by the detail endpoint, secrets masked."""

    description: str = ""
    projects: list[str] = []
    hosts: list[str] = []
    password: str
    root_password: str
    key: str
    token: str


# Fields the serializer may read from the row; secrets are masked separately.
CREDENTIAL_PUBLIC_FIELDS = CredentialOut.model_fields.keys() - set(SECRET_FIELDS)
