"""Run preflight checks.

Validates every resource bound to a play BEFORE any Kubernetes resource is
created: the run must not start when a bound resource (inventory, host
credentials, connected network / VPN) cannot be used. Failures surface as
PreflightError with an HTTP status code so the caller can persist a failed
Run record and return an actionable message.

Failure taxonomy:
  400 — user configuration error (no inventory, host without address)
  422 — credential/validation error (Fernet decrypt, invalid VPN config)
  502 — external provider error (e.g. Tailscale ephemeral-key mint failed)
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from cryptography.fernet import InvalidToken, MultiFernet

from shared.crypto.fernet import namespace_cipher
from shared.observability.logging import get_logger
from tenant.services import vpn_hook
from tenant.services.credential_secrets import SecretLookupError, has_source, secret_value
from tenant.services.inventory_rendering import (
    DecryptFn,
    HostCredentialError,
    InventoryRenderError,
    build_inventory_artifacts,
)

logger = get_logger(__name__)

# ansible-vault ID label: `--vault-id <label>@<file>` splits on "@".
_VAULT_ID = re.compile(r"^[A-Za-z0-9_.\-]+$")


class PreflightError(Exception):
    """A bound resource failed validation; the run must not start."""

    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass
class PreflightArtifacts:
    """Pre-validated, ready-to-use materials for job creation."""

    inventory_json: str
    ssh_key_files: dict[str, str] = field(default_factory=dict)
    host_aliases: dict[str, str] = field(default_factory=dict)
    vpn_attachment: Any | None = None
    vpn_socks5: str | None = None
    # Ephemeral VPN credential identity, needed to revoke it if job/secret
    # creation fails before a Run row exists to hang the token off of.
    vpn_cleanup_token: str | None = None
    vpn_network_type: str | None = None
    vpn_network_config: dict | None = None
    # (vault ID, password) per vault credential; the ID is "" for a lone unlabelled one
    vault_secrets: list[tuple[str, str]] = field(default_factory=list)
    galaxy_url: str = ""
    galaxy_auth_url: str = ""
    galaxy_token: str = ""


def _build_decrypt(fernet_key: str, namespace: str) -> DecryptFn:
    """Return a decrypt callable bound to *namespace*'s data key.

    Raises HostCredentialError lazily (only when an encrypted value is actually
    encountered) so plays without host secrets still run on a misconfigured
    server rather than failing spuriously.
    """
    ciphers: list[MultiFernet] = []  # resolved on the first secret, not before

    def decrypt(ciphertext: str) -> str:
        if not ciphers:
            try:
                if not fernet_key:
                    raise ValueError("FERNET_SECRET_KEY is unset")
                ciphers.append(namespace_cipher(namespace))
            except (ValueError, TypeError, RuntimeError) as exc:
                raise HostCredentialError(
                    "Server is missing a valid FERNET_SECRET_KEY configuration; "
                    "host credentials cannot be decrypted"
                ) from exc
        return ciphers[0].decrypt(ciphertext.encode()).decode()

    return decrypt


def run_preflight(
    play, namespace: str, fernet_key: str, job_name: str, vpn_adapter
) -> PreflightArtifacts:
    """Validate all bound resources; cheap local checks first, network I/O last."""

    # 1+2. Inventory bound, non-empty, addressable, credentials decryptable.
    try:
        inventory = build_inventory_artifacts(
            getattr(play, "inventory", None), _build_decrypt(fernet_key, namespace)
        )
    except InventoryRenderError as e:
        raise PreflightError(str(e), 400) from e
    except SecretLookupError as e:
        raise PreflightError(str(e), 502) from e
    except HostCredentialError as e:
        raise PreflightError(str(e), 422) from e

    # 2b. Vault credentials: decryptable and usable as --vault-id labels.
    vault_secrets = _vault_secrets(play, namespace, fernet_key)
    galaxy_url, galaxy_auth_url, galaxy_token = _galaxy_server(play, namespace, fernet_key)

    # 3. Connected network: config valid and ephemeral key mintable. The mint
    #    itself is the check — if the provider API rejects us now, it would
    #    reject the sidecar later; no Kubernetes resource exists yet.
    vpn_attachment = None
    vpn_socks5 = None
    connected_network = getattr(play, "connected_network", None)
    if connected_network is not None:
        network_name = getattr(connected_network, "name", "?")
        if (vpn := vpn_hook.backend()) is None:
            raise PreflightError(vpn_hook.UNAVAILABLE, 422)
        try:
            vpn_attachment = vpn.build_attachment(connected_network, job_name, vpn_adapter)
        except ValueError as e:
            raise PreflightError(
                f"Connected network '{network_name}' has an invalid configuration: {e}", 422
            ) from e
        except Exception as e:
            logger.exception(
                "run.vpn_preflight_failed",
                job_name=job_name,
                network=network_name,
                namespace=namespace,
            )
            raise PreflightError(
                f"Connected network '{network_name}' failed to provision: {e}", 502
            ) from e
        vpn_socks5 = getattr(vpn_attachment, "socks5_proxy", None)
        vpn_cleanup_token = getattr(vpn_attachment, "cleanup_token", None)
        vpn_network_type = str(connected_network.type)
        vpn_network_config = json.loads(connected_network.config)
    else:
        vpn_cleanup_token = None
        vpn_network_type = None
        vpn_network_config = None

    return PreflightArtifacts(
        inventory_json=inventory.json,
        ssh_key_files=inventory.ssh_key_files,
        host_aliases=inventory.host_aliases,
        vpn_attachment=vpn_attachment,
        vpn_socks5=vpn_socks5,
        vpn_cleanup_token=vpn_cleanup_token,
        vpn_network_type=vpn_network_type,
        vpn_network_config=vpn_network_config,
        vault_secrets=vault_secrets,
        galaxy_url=galaxy_url,
        galaxy_auth_url=galaxy_auth_url,
        galaxy_token=galaxy_token,
    )


def _decrypt_secret(credential, field_name: str, namespace: str, fernet_key: str) -> str:
    name = getattr(credential, "name", "?")
    try:
        return secret_value(credential, field_name, _build_decrypt(fernet_key, namespace))
    except SecretLookupError as e:
        raise PreflightError(str(e), 502) from e
    except (InvalidToken, HostCredentialError) as e:
        raise PreflightError(
            f"Credential '{name}' cannot be decrypted. It may have been encrypted with "
            "a different FERNET_SECRET_KEY; re-save the credential.",
            422,
        ) from e


def _vault_secrets(play, namespace: str, fernet_key: str) -> list[tuple[str, str]]:
    """The play's (vault ID, decrypted password) pairs, in vault ID order."""
    credentials = list(getattr(play, "vault_credentials", None) or [])
    secrets = []
    for credential in credentials:
        name = getattr(credential, "name", "?")
        vault_id = (getattr(credential, "username", "") or "").strip()
        if vault_id and not _VAULT_ID.fullmatch(vault_id):
            raise PreflightError(
                f"Vault credential '{name}' has an invalid vault ID: use letters, digits, "
                "'.', '_' and '-' only",
                422,
            )
        if not vault_id and len(credentials) > 1:
            raise PreflightError(
                f"Vault credential '{name}' needs a vault ID: the play uses several", 422
            )
        if not (getattr(credential, "password", "") or "") and not has_source(
            credential, "password"
        ):
            raise PreflightError(f"Vault credential '{name}' has no vault password", 422)
        secrets.append((vault_id, _decrypt_secret(credential, "password", namespace, fernet_key)))
    if len({vault_id for vault_id, _ in secrets}) != len(secrets):
        raise PreflightError("The play's vault credentials share a vault ID", 422)
    return secrets


def _galaxy_server(play, namespace: str, fernet_key: str) -> tuple[str, str, str]:
    """The project's Galaxy server URL, SSO token URL and decrypted token, or ("", "", "")."""
    credential = getattr(getattr(play, "project", None), "galaxy_credential", None)
    if credential is None:
        return "", "", ""
    name = getattr(credential, "name", "?")
    url = (getattr(credential, "url", "") or "").strip()
    if not url.startswith("https://"):
        raise PreflightError(f"Galaxy credential '{name}' needs an https:// URL", 422)
    auth_url = (getattr(credential, "auth_url", "") or "").strip()
    if auth_url and not auth_url.startswith("https://"):
        raise PreflightError(f"Galaxy credential '{name}' needs an https:// SSO token URL", 422)
    token = ""
    if getattr(credential, "token", "") or has_source(credential, "token"):
        token = _decrypt_secret(credential, "token", namespace, fernet_key)
    return url, auth_url, token
