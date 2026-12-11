# External secret stores

A credential's secret field can be read from a secret store when a run
starts, instead of being stored in Tauto. The code is in
`tenant/services/credential_secrets.py`.

## Stores

A store is itself a credential, of one of two types:

| Type | Columns | `inputs` |
|---|---|---|
| `hashicorp_vault` (also OpenBao) | `url` (https), `token`, or AppRole: `username` = role ID, `password` = secret ID | `namespace`, `kv_mount` (default `secret`), `auth_mount` (default `approle`) |
| `aws_secrets_manager` | `username` = access key ID, `password` = secret access key | `region` |

A store's own secrets can't come from another store.

## Input sources

`CredentialInputSource` links one secret field of a credential to a store:
`field`, the store, `path`, `key` and `version`. The credential form posts the
list as JSON in `input_sources`:

- left out, the saved list is kept;
- `"[]"` clears it.

A source is refused (422) when its field isn't a secret field of the
credential's type, when the store doesn't exist or isn't a store, or when its
path is empty. Deleting a store that is still in use is a 409 that names the
credentials using it.

The lookups:

- **Vault**: KV v2, `GET {url}/v1/{kv_mount}/data/{path}` (`?version=` when
  set), then `data.data[key]`. With AppRole, it first logs in at
  `POST /v1/auth/{auth_mount}/login`. It sends `X-Vault-Namespace` when the
  store has a namespace.
- **AWS**: `GetSecretValue` (`VersionId` when set). With a key, `SecretString`
  is read as JSON and the key taken from it; without one, the whole string is
  the value. Requests are signed with SigV4 by stdlib code, checked against the
  AWS test suite and against botocore. That keeps boto3 out of the tenant image.

## Where it applies

`secret_value(credential, field, decrypt)` is the one function that reads a
secret, in four places:

- host credentials (`inventory_rendering._decrypt_host_secret`);
- vault and galaxy credentials (`run_preflight._decrypt_secret`);
- the project's git credential (`runner_inputs._decrypt_credentials`);
- cloud credentials of inventory syncs (`cloud_credentials.cloud_env`).

Each credential object is looked up once per run, so a host credential shared
by many hosts asks its store once. A failed lookup stops the run before any
Kubernetes resource exists: preflight answers 502 with the credential, the
field, the store and the reason, never a value. Each lookup is logged as
`secret_store.lookup`, with no value.

`POST /api/v1/credentials/{name}/test` reads every sourced field the way a run
does and reports `{field, ok, error}` per field.

## Limits

- Stores are reached through `public_transport` (the SSRF guard) and the API's
  egress policy, so a Vault on a private network can't be used. That waits for
  an on-prem mode.
- Only Vault KV v2 and AWS Secrets Manager are supported. Azure Key Vault and
  CyberArk are not.
- A secret read from a store is not cached across runs.
