"""Credential secrets: the one place a credential's secret field is read.

``secret_value(credential, field, decrypt)`` gives the plaintext of a field:
from its secret store when the field has an input source
(``CredentialInputSource``), else by decrypting the stored column. Every run
path reads secrets through it: host credentials (inventory_rendering), vault
and galaxy credentials (run_preflight), git credentials (runner_inputs) and
cloud credentials (cloud_credentials).

Stores:
- ``hashicorp_vault`` (also OpenBao): KV v2, ``GET {url}/v1/{kv_mount}/data/{path}``,
  with a token or AppRole login (``auth/{auth_mount}/login``) and an optional
  ``X-Vault-Namespace``.
- ``aws_secrets_manager``: ``GetSecretValue``, signed with SigV4 by hand
  (stdlib) rather than pulling boto3 into the tenant image.

Both go through ``public_transport`` (SSRF guard): a store on a private
network can't be reached. Errors name the credential, the field and the
store, never a value. A lookup is done once per credential object, so a host
credential shared by 200 hosts asks its store once per run.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import re
from collections.abc import Callable
from urllib.parse import quote

import httpx

from shared.observability.logging import get_logger
from shared.web.outbound import public_transport

logger = get_logger(__name__)

TIMEOUT = httpx.Timeout(10.0)
_CACHE = "_tauto_external_secrets"


class SecretLookupError(RuntimeError):
    """A secret store did not give a field's value (502 at preflight)."""


def _source_for(credential, field: str):
    for source in getattr(credential, "input_sources", None) or []:
        if source.field == field:
            return source
    return None


def has_source(credential, field: str) -> bool:
    """Whether *field* is read from a secret store."""
    return _source_for(credential, field) is not None


def secret_value(credential, field: str, decrypt: Callable[[str], str]) -> str:
    """The plaintext of *credential*'s *field*; *decrypt* turns a stored column into it."""
    source = _source_for(credential, field)
    if source is None:
        stored = getattr(credential, field, "") or ""
        return decrypt(stored) if stored else ""
    cache = credential.__dict__.setdefault(_CACHE, {})
    if field not in cache:
        cache[field] = lookup(source, decrypt, getattr(credential, "name", "?"))
    return cache[field]


def lookup(source, decrypt: Callable[[str], str], owner: str = "?") -> str:
    """Read one input source from its store. Raises SecretLookupError."""
    store = source.source
    where = f"credential '{owner}', field {source.field}, store '{getattr(store, 'name', '?')}'"
    try:
        kind = str(getattr(store.type, "value", store.type))
        if kind == "hashicorp_vault":
            value = _vault(store, source, decrypt)
        elif kind == "aws_secrets_manager":
            value = _aws(store, source, decrypt)
        else:
            raise SecretLookupError("not a secret store")
    except SecretLookupError as e:
        raise SecretLookupError(f"Secret lookup failed ({where}): {e}") from None
    except httpx.HTTPError as e:
        from tenant.services.run_notifications import delivery_error

        raise SecretLookupError(f"Secret lookup failed ({where}): {delivery_error(e)}") from None
    except Exception as e:  # noqa: BLE001 -- reported by type only: never the value
        raise SecretLookupError(f"Secret lookup failed ({where}): {type(e).__name__}") from None
    logger.info("secret_store.lookup", owner=owner, field=source.field, store=store.name)
    return value


def _pick(data: dict, key: str, what: str) -> str:
    if key not in data:
        raise SecretLookupError(f"{what} has no key {key!r}")
    value = data[key]
    return value if isinstance(value, str) else json.dumps(value)


# ── HashiCorp Vault / OpenBao ──────────────────────────────────────


def _vault(store, source, decrypt) -> str:
    base = (store.url or "").rstrip("/")
    if not base.startswith("https://"):
        raise SecretLookupError("the store needs an https:// URL")
    inputs = store.inputs or {}
    headers = {"X-Vault-Namespace": inputs["namespace"]} if inputs.get("namespace") else {}
    with httpx.Client(transport=public_transport(), timeout=TIMEOUT) as client:
        token = decrypt(store.token) if store.token else ""
        if not token:
            role_id = store.username or ""
            secret_id = decrypt(store.password) if store.password else ""
            if not role_id or not secret_id:
                raise SecretLookupError("the store has neither a token nor an AppRole")
            mount = quote(inputs.get("auth_mount") or "approle", safe="/")
            login = client.post(
                f"{base}/v1/auth/{mount}/login",
                json={"role_id": role_id, "secret_id": secret_id},
                headers=headers,
            )
            login.raise_for_status()
            token = (login.json().get("auth") or {}).get("client_token") or ""
            if not token:
                raise SecretLookupError("the AppRole login gave no token")
        kv = quote(inputs.get("kv_mount") or "secret", safe="/")
        params = {"version": source.version} if source.version else None
        response = client.get(
            f"{base}/v1/{kv}/data/{quote(source.path.strip('/'), safe='/')}",
            headers={**headers, "X-Vault-Token": token},
            params=params,
        )
        if response.status_code == 404:
            raise SecretLookupError("no secret at that path")
        response.raise_for_status()
        data = ((response.json().get("data") or {}).get("data")) or {}
    return _pick(data, source.key, "the secret")


# ── AWS Secrets Manager (SigV4 by hand) ────────────────────────────


def _sign(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode(), hashlib.sha256).digest()


def sigv4_headers(
    *,
    access_key: str,
    secret_key: str,
    region: str,
    service: str,
    host: str,
    method: str,
    path: str,
    body: bytes,
    headers: dict[str, str],
    now: dt.datetime,
) -> dict[str, str]:
    """The SigV4 ``Authorization`` and ``X-Amz-Date`` headers for one request (no query)."""
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = amz_date[:8]
    signed = {k.lower(): v.strip() for k, v in headers.items()}
    signed |= {"host": host, "x-amz-date": amz_date}
    names = sorted(signed)
    canonical = "\n".join(
        [
            method,
            path,
            "",
            "".join(f"{n}:{signed[n]}\n" for n in names),
            ";".join(names),
            hashlib.sha256(body).hexdigest(),
        ]
    )
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()]
    )
    key = _sign(f"AWS4{secret_key}".encode(), day)
    for part in (region, service, "aws4_request"):
        key = _sign(key, part)
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return {
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
            f"SignedHeaders={';'.join(names)}, Signature={signature}"
        ),
        "X-Amz-Date": amz_date,
    }


def _aws(store, source, decrypt) -> str:
    region = (store.inputs or {}).get("region") or ""
    # Checked on save too; again here because it becomes the host the request goes to.
    if not re.fullmatch(r"[a-z]{2}(-[a-z]+)+-\d", region):
        raise SecretLookupError("the store needs a valid AWS region")
    access_key = store.username or ""
    secret_key = decrypt(store.password) if store.password else ""
    if not access_key or not secret_key:
        raise SecretLookupError("the store needs an access key and a secret key")
    host = f"secretsmanager.{region}.amazonaws.com"
    payload: dict = {"SecretId": source.path}
    if source.version:
        payload["VersionId"] = source.version
    body = json.dumps(payload).encode()
    headers = {
        "Content-Type": "application/x-amz-json-1.1",
        "X-Amz-Target": "secretsmanager.GetSecretValue",
    }
    headers |= sigv4_headers(
        access_key=access_key,
        secret_key=secret_key,
        region=region,
        service="secretsmanager",
        host=host,
        method="POST",
        path="/",
        body=body,
        headers=headers,
        now=dt.datetime.now(dt.UTC),
    )
    with httpx.Client(transport=public_transport(), timeout=TIMEOUT) as client:
        response = client.post(f"https://{host}/", content=body, headers=headers)
    if response.status_code >= 400:
        try:
            kind = str(response.json().get("__type", ""))
        except ValueError:
            kind = ""
        raise SecretLookupError(f"AWS said {kind.split('#')[-1] or response.status_code}")
    text = response.json().get("SecretString")
    if text is None:
        raise SecretLookupError("the secret is binary, not text")
    if not source.key:
        return text
    try:
        data = json.loads(text)
    except ValueError:
        raise SecretLookupError("the secret is not JSON, so it has no keys") from None
    if not isinstance(data, dict):
        raise SecretLookupError("the secret is not a JSON object")
    return _pick(data, source.key, "the secret")
