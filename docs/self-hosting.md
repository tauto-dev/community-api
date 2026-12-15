# Self-hosting Tauto (community edition)

Tauto runs Ansible playbooks as Jobs on a Kubernetes cluster. The community edition is the
same product as one workspace (`community`) on your own machines: a Docker Compose stack
(Postgres, Redis, the root API, the tenant API, the web app) plus a Kubernetes cluster that
executes the playbooks. It never sends email and never calls home.

You need to know Docker. You do not need to know Tauto or Kubernetes: this page covers the
small amount of Kubernetes involved.

To run Tauto from source to work on it, see [`development.md`](development.md) instead.

## Prerequisites

- A Linux host for the stack with Docker Engine 24+ and the Compose plugin, 2 CPU and 4 GB RAM.
- A Kubernetes cluster for the playbook runs, 1.30 or newer (the admission policies need it).
  A single-node k3s works, on the same host or another one. Section 1 installs it.
- The host running Compose can reach the cluster API (port 6443) and the internet, or your own
  registry, to pull images.
- `kubectl` and `openssl` on the machine where you prepare the configuration.

## Images

Everything is pulled from `ghcr.io/<owner>/...`. `<owner>` is the `TAUTO_IMAGE_OWNER` value in
your `.env`: the GitHub user or organisation that publishes the images you use (or your own
copy, if you build and push them yourself).

| Image | Role |
|---|---|
| `community-api-root` | Root API: sign-in, users, invitations, tokens |
| `community-api-tenant` | Tenant API: projects, plays, runs, creates the Kubernetes Jobs |
| `community-app` | The web app |
| `community-ansible:<major>` | Playbook runner image (`13` by default), started in the cluster |

`TAUTO_VERSION` is required and is the one release of the API images and the web app (for
example `0.2.0`); the runner has its own tag. Each release publishes `X.Y.Z`, `X.Y`, `X` and
`latest`. Pin the full `X.Y.Z`: database migrations only go forward, so upgrade deliberately
(section 10).

### The runner image must be in a registry

At start the tenant API looks for every image listed in `ANSIBLE_IMAGES` in its registry.
In the community edition a missing image is not fatal (`RUNNER_IMAGE_CHECK=warn`, the default):
the tenant boots and logs `runner_image_unverified`, but runs fail with a 503 that names the
image. Fix it by publishing the image to a registry the tenant container can reach, or by
pre-pulling it on the cluster nodes, then restart the tenant. Set `RUNNER_IMAGE_CHECK=strict`
to refuse to boot instead. The cluster nodes must be able to pull the image to run it. With the
default image that needs outbound access to `ghcr.io`. To use your own registry (air-gapped,
private mirror), push the image there and set
`ANSIBLE_IMAGES=13=registry.example.com/community-ansible:13` in `.env`
(`label=image`, comma-separated, the first is the default). The check is plain
`https`, then `http`, registry v2, with anonymous access.

## 1. A Kubernetes cluster (k3s)

On the machine that will run the playbooks:

```bash
curl -sfL https://get.k3s.io | INSTALL_K3S_EXEC="server --tls-san <host-name-or-ip>" sh -
sudo k3s kubectl get nodes          # Ready
```

`<host-name-or-ip>` is the address the Compose host will use to reach the API
(`https://<host-name-or-ip>:6443`); it must be in the certificate. Copy
`/etc/rancher/k3s/k3s.yaml` to the machine where you run `kubectl` and replace `127.0.0.1` in it
by that address. Any other conformant cluster works the same way.

## 2. Give Tauto its cluster access

Get the deployment files (`deploy/`) from this repository, then:

```bash
kubectl apply -f deploy/runner-rbac.yml
```

This creates the `runner` service account and the policies that confine it:

- The runner can manage namespaces cluster-wide and nothing else outside the namespaces it
  creates itself. The tenant API makes one Kubernetes namespace per Tauto namespace and labels
  it `tauto.io/tenant=true` and `pod-security.kubernetes.io/enforce=restricted`.
- Admission policies in the file refuse any namespace the runner creates without those labels,
  refuse the runner changing a namespace's labels afterwards, and keep it out of `kube-system`
  and every namespace it did not create.
- Whatever creates a pod in a tenant namespace (the runner, or the Job controller on its behalf),
  the pod may not be privileged, may not use `hostPath`, host networking, PID or IPC, or host
  ports, and may not add Linux capabilities.

These are native Kubernetes `ValidatingAdmissionPolicy` objects (1.30+, on by default in k3s),
and Pod Security is the built-in admission plugin: nothing else to install. They are the
default path, not an extra: do not skip the apply.

The file also creates a `runner-token` Secret: the long-lived token the tenant API uses from
outside the cluster. Read the three values for `.env`:

```bash
# K8S_DEFAULT_SA_TOKEN
kubectl get secret runner-token -n default -o jsonpath='{.data.token}' | base64 -d
# K8S_DEFAULT_CA_CERT (leave it base64, as printed)
kubectl get secret runner-token -n default -o jsonpath='{.data.ca\.crt}'
# K8S_DEFAULT_HOST
echo https://<host-name-or-ip>:6443
```

**Treat that token as a cluster credential.** It is long-lived, it sits in `deploy/.env` and in
the tenant container's environment (anyone who can run `docker inspect` or `docker exec` on the
Docker host can read it), and with it someone can create namespaces and run pods in them, read
every Secret in the tenant namespaces (your playbook credentials and SSH keys) and delete those
namespaces. The policies above keep it from becoming a node or cluster takeover, but they do not
make it harmless. So: restrict who can use the Docker host and read `.env`
(`chmod 600 deploy/.env`), and **firewall the API server port (6443) so only the Docker host can
reach it**.

The token does not rotate by itself. To rotate it, delete the `runner-token` Secret, re-apply
the file, update `.env` and restart the tenant. (Running the tenant API inside the cluster,
under the `runner` service account, needs none of this: see "In-cluster" below.)

## 3. Configure and start

```bash
cp deploy/.env.example deploy/.env
$EDITOR deploy/.env       # every secret has the command that generates it in a comment
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d
docker compose -f deploy/compose.yaml --env-file deploy/.env ps    # all healthy
```

The required values:

| Variable | What |
|---|---|
| `TAUTO_IMAGE_OWNER`, `TAUTO_VERSION` | Where the images come from (see Images) |
| `FRONTEND_URL` | Public URL of the web app, no trailing slash (e.g. `https://tauto.example.com`) |
| `POSTGRES_PASSWORD` | Database password |
| `REDIS_PASSWORD` | Redis password (`openssl rand -hex 24`: hex only, it goes into a URL) |
| `SECRET_KEY` | Session secret, 32+ characters |
| `INTERNAL_SHARED_SECRET` | Service-to-service secret shared by root, tenant and web |
| `FERNET_SECRET_KEY` | Encrypts stored credentials at rest. Lose it and they are unreadable |
| `JWT_PRIVATE_KEY`, `JWT_PUBLIC_KEY` | Ed25519 token signing keys. Only root gets the private key |
| `JWT_COOKIE_ENC_KEY` | Encrypts the web app's session cookie (base64 of 32 bytes) |
| `K8S_DEFAULT_HOST`, `_SA_TOKEN`, `_CA_CERT`, `_VERIFY_SSL` | The cluster from step 2 |

The compose file also sets `TAUTO_EDITION=community` and `AUTO_MIGRATE=true`: the databases are
created and migrated at start. Startup order is Postgres and Redis, then tenant, then root (it
creates the `community` namespace through the tenant), then web.

The web app, and the two APIs, listen on `127.0.0.1` only (3000, 5000, 5001). Postgres and
Redis have no published port, and Redis requires `REDIS_PASSWORD`. The apps connect to Postgres
as its `postgres` superuser because the tenant API creates a database per workspace
(`CREATE DATABASE`) and migrates it: a narrower role would need `CREATEDB` plus ownership of
every database it creates, and the gain is small while Postgres is only reachable inside the
Compose network. All four services have a health check, so `up --wait` covers them.

**HTTPS is required for anything but `http://localhost`.** Session cookies are `Secure`-only
outside development, so browsers drop them over plain `http://` from another machine: sign-in
and OIDC fail with no obvious error. Put a TLS reverse proxy (Caddy, nginx, Traefik) on the Docker
host in front of `127.0.0.1:3000`, and set `FRONTEND_URL` to its public `https://` address. To
publish the port directly instead, set `WEB_BIND` (see `.env.example`), but only behind TLS and
**only after the administrator has registered** (section 4).

`K8S_DEFAULT_HOST` and `K8S_DEFAULT_SA_TOKEN` are required, but nothing checks them at start: the
stack reports healthy and `/health` does not test the cluster, so a wrong host, token or CA only
shows up when the first playbook run starts and fails. Check them now, from the Docker host:

```bash
set -a; . deploy/.env; set +a
curl -s --cacert <(printf '%s' "$K8S_DEFAULT_CA_CERT" | base64 -d) \
  -H "Authorization: Bearer $K8S_DEFAULT_SA_TOKEN" "$K8S_DEFAULT_HOST/api/v1/namespaces/default" | head -5
```

A JSON `Namespace` (or a `Forbidden` naming the `runner` service account) means the address,
certificate and token work; a TLS or connection error means they do not.

## 4. First user

Open `FRONTEND_URL` and register. **The first account becomes the administrator** of the
`community` namespace. After that, registration is closed: anyone else needs an invite link
(without one, the API answers 403). Register the administrator right after the stack comes up, and before you publish the web port
or point a proxy at it: until then, whoever reaches the page first owns the instance.

## 5. Inviting users and resetting passwords

There is no email, so both are links that you copy and send yourself.

- **Invite:** Members, Invite. Pick the roles, set the lifetime (default 48 hours) and copy the
  link. It opens a "Set your password" page; the new user is signed in with the chosen roles.
  The link stays available in the pending invitations list until it is used or expires.
- **Reset a password:** Members, "Generate reset link" on the person. The link is single use,
  valid 24 hours, sets a new password and ends their sessions. Generating a new one cancels the
  previous link. You need write permission on members, and you can only do it for users whose
  roles you could grant yourself.

## 6. Recovery from the command line

When nobody can sign in as administrator, or a 2FA device is lost, run the recovery CLI on the
server. No sign-in is needed. Each command prints one line and writes an audit entry as `cli`:

```bash
docker compose -f deploy/compose.yaml --env-file deploy/.env exec root \
  python -m root.cli community <command> <email-or-name>
```

| Command | Effect |
|---|---|
| `grant-admin` | Make the user an administrator of the namespace |
| `reset-2fa` | Remove the user's 2FA and end their sessions |
| `delete-user` | Delete the account for good; refuses to delete the last administrator. Also clears an account that an older version left disabled |

## 7. Single sign-on with your own OIDC provider (optional)

Any OpenID Connect provider (Keycloak, Authentik, Entra ID, Google Workspace...). In the
provider, create a confidential client with the redirect URI
`<FRONTEND_URL>/authentication/oauth/oidc/callback`, then set in `.env`:

```bash
OAUTH_OIDC_METADATA_URL=https://idp.example.com/.well-known/openid-configuration
OAUTH_OIDC_CLIENT_ID=...
OAUTH_OIDC_CLIENT_SECRET=...
OAUTH_OIDC_DISPLAY_NAME=Company SSO        # label on the sign-in button
OAUTH_OIDC_DEFAULT_ROLE=                   # role name given to people who sign in for the first time
```

Restart root. The sign-in page then shows the button. Someone with an unknown email is created
with `OAUTH_OIDC_DEFAULT_ROLE`; with that variable empty, only invited or existing users can
sign in. Set `ROOT_EXTERNAL_URL` to the address of the root API as browsers reach it.
Password sign-in stays available alongside: setting these variables adds the SSO button, it does
not remove the password form. There is no setting that turns password sign-in off.

Roles are not read from the provider in community: everyone who signs in for the first time gets
`OAUTH_OIDC_DEFAULT_ROLE`, and you change roles inside Tauto (Members). Per-workspace SSO with
role mapping and SCIM is SaaS only.

### Example: Keycloak

1. In your realm, **Clients → Create client**: type `OpenID Connect`, Client ID `tauto`.
2. **Client authentication: ON**, **Standard flow** checked (nothing else is needed: no
   service account, no implicit flow).
3. **Valid redirect URIs**: `<FRONTEND_URL>/authentication/oauth/oidc/callback`
   (for example `https://tauto.example.com/authentication/oauth/oidc/callback`).
   **Web origins**: `<FRONTEND_URL>`.
4. Copy the secret from the client's **Credentials** tab.
5. Make sure users have an email address: Tauto matches accounts by email.
6. In `.env`:

```bash
OAUTH_OIDC_METADATA_URL=https://keycloak.example.com/realms/<realm>/.well-known/openid-configuration
OAUTH_OIDC_CLIENT_ID=tauto
OAUTH_OIDC_CLIENT_SECRET=<secret from step 4>
OAUTH_OIDC_DISPLAY_NAME=Keycloak
OAUTH_OIDC_DEFAULT_ROLE=<a role name that exists in Members, e.g. a read-only role>
ROOT_EXTERNAL_URL=https://tauto-api.example.com
```

7. Restart root: `docker compose -f deploy/compose.yaml --env-file deploy/.env up -d root`.

Troubleshooting: "Invalid redirect_uri" at Keycloak means the URI in step 3 differs from
`FRONTEND_URL` (scheme, host and port must match exactly). The metadata URL must be reachable
from the root container, not just from your browser.
Password sign-in stays available alongside.

Removing a member deletes their account. If `OAUTH_OIDC_DEFAULT_ROLE` is set, the identity
provider stays the source of truth: the person gets a new account at their next SSO sign-in, so
also remove them at the identity provider.

## 8. Pod security and optional hardening

**Pod security is on by default** (step 2): playbook namespaces enforce the `restricted` Pod
Security level, which Tauto's run pods satisfy (non-root, read-only filesystem, all
capabilities dropped, `RuntimeDefault` seccomp, no service account token). The admission
policies in `runner-rbac.yml` apply to every pod the runner creates, without exception.

Optional, on top of that:

- **gVisor.** Install gVisor (`runsc`) on the cluster nodes, create a `RuntimeClass` for it
  (`handler: runsc`), and set `RUNNER_RUNTIME_CLASS=<its name>` in `.env`. Playbook pods then
  run in the sandbox. It is allowed but never required by the policies.
- **More cluster policy.** If several people can write playbooks, you can add a policy engine
  (Kyverno, for example) for default-deny NetworkPolicies and image allow-lists in the
  `tauto.io/tenant=true` namespaces. Tauto ships none: the policies in `runner-rbac.yml` are
  the baseline.

## 9. Optional observability

Nothing is exported unless you ask. Tauto speaks open standards, so you connect the tools you
already run; none is required and none ships with Tauto. `METRICS_ENABLED`, `OTEL_EXPORTER_OTLP_ENDPOINT`
and `SENTRY_DSN` are in `.env.example` and already passed to root and tenant by the compose file: set
them in `.env` and run `up -d`. The log settings are not in the compose file: add them to the
`environment` of `root` and `tenant` yourself.

| Variable | What Tauto does | Tools that work |
|---|---|---|
| `METRICS_ENABLED=true` | Serves `GET /metrics` (Prometheus format) on root and tenant | Prometheus, VictoriaMetrics, Grafana Alloy or Agent, any agent that scrapes Prometheus |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Pushes traces, metrics and logs over OTLP (`OTEL_EXPORTER_OTLP_PROTOCOL`, default `http/protobuf`; `OTEL_SERVICE_NAME` renames the service) | OpenTelemetry Collector, Grafana (Tempo, Loki, Mimir), SigNoz, Jaeger, Uptrace, HyperDX, Datadog, New Relic, Honeycomb |
| `SENTRY_DSN` | Sends error reports (Sentry protocol, so not tied to one product) | GlitchTip, Sentry (self-hosted or cloud) |
| `LOG_FORMAT=json`, `LOG_LEVEL` | Logs to stdout, as JSON if asked | Loki with Promtail, Fluent Bit, Vector, Filebeat, or your Docker/Kubernetes log pipeline |
| `GET /health` | Health check on root and tenant | Uptime Kuma, Kubernetes probes, Blackbox exporter |

Notes:
- `/metrics` has no authentication. Do not publish port 5000 or 5001 to the internet: scrape from
  the Docker network, or restrict it at your reverse proxy.
- Only the endpoints you set receive data. Tauto never reports to its authors.
- A simple self-hosted setup: Prometheus scraping `/metrics`, Grafana for dashboards, Loki for
  logs, GlitchTip for errors.

### Reporting on your data (BI tools)

Metabase, Grafana (PostgreSQL data source), Superset or Redash can read Tauto's Postgres
directly. Nothing in Tauto talks to them. Never give them the superuser: create a read-only role
on each database you want to query (the root database, and the workspace database, named after the
workspace):

```bash
docker compose -f deploy/compose.yaml --env-file deploy/.env exec -T database psql -U postgres <<'SQL'
CREATE ROLE bi_readonly LOGIN PASSWORD 'choose-a-password';
SQL
for db in tauto community; do   # root database, then the workspace database
  docker compose -f deploy/compose.yaml --env-file deploy/.env exec -T database psql -U postgres -d "$db" -c "
    GRANT CONNECT ON DATABASE $db TO bi_readonly;
    GRANT USAGE ON SCHEMA public TO bi_readonly;
    GRANT SELECT ON ALL TABLES IN SCHEMA public TO bi_readonly;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO bi_readonly;"
done
```

Credentials are encrypted with `FERNET_SECRET_KEY`, but still hide the credentials and user tables
in the BI tool. The tables are an internal schema that can change between versions: for anything
you depend on, use the API instead.

## 10. Upgrades and backups

**Back up first, then upgrade:**

```bash
# Every database (root and workspace) in one file
docker compose -f deploy/compose.yaml --env-file deploy/.env exec -T database \
  pg_dumpall -U postgres | gzip > tauto-$(date +%F).sql.gz
```

Also keep `deploy/.env` somewhere safe and separate from the dump. Without `FERNET_SECRET_KEY`
the stored credentials in a restored database cannot be decrypted. Redis only holds caches,
sessions and live run logs; it does not need a backup (keep its password in `.env`).

**Restore into an empty database, never into a running stack.** At start the apps create and
migrate their databases, so a started stack already has them and the dump's `CREATE DATABASE`
statements hit existing databases. With the stack stopped and the old volume out of the way (or on a new host):

```bash
docker compose -f deploy/compose.yaml --env-file deploy/.env down      # keeps the volume
# new volume: remove the old one only if you are sure of your backup (docker volume rm tauto_postgres_data),
# or change the project name with -p to start from a fresh one
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d database
gunzip -c tauto-DATE.sql.gz | docker compose -f deploy/compose.yaml --env-file deploy/.env exec -T database psql -U postgres
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d
```

(Errors saying the `postgres` role and the `tauto` database already exist are harmless: the
image creates both, and the dump then fills them. Any other error is not.)

**Upgrade:**

1. Read the release notes of the version you are moving to.
2. Take the backup above: migrations only go forward, so an older version cannot run on a
   migrated database.
3. Set the new full version in `deploy/.env` (`TAUTO_VERSION=X.Y.Z`; never `latest`), then:

```bash
docker compose -f deploy/compose.yaml --env-file deploy/.env pull
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d
```

Database migrations run at start (`AUTO_MIGRATE=true`, upgrade only, serialised across
replicas). A failed migration stops the container instead of starting on a half-migrated
database: read `docker compose logs root tenant`, fix, start again. Going back to an older
version means restoring the backup taken before the upgrade.

## In-cluster

If you would rather run the tenant API inside the cluster it manages, run it as a Deployment
with `serviceAccountName: runner`. Kubernetes then mounts a short-lived rotating token and the
CA, and `K8S_DEFAULT_*` are not needed. The Compose file is for the out-of-cluster layout
above.

## Troubleshooting

- **Runs fail with 503 naming the runner image (or the tenant logs `runner_image_unverified`).** The
  registry check failed. From the tenant container, can you reach the registry, and is the tag
  there? See "The runner image must be in a registry".
- **Runs fail with `forbidden` or cannot reach the cluster.** `K8S_DEFAULT_HOST` must be
  reachable from inside the container (not `127.0.0.1`) and in the API certificate
  (`--tls-san`); check the token and CA values.
- **Root exits at boot with a message about a weak or unset secret.** `SECRET_KEY` and
  `INTERNAL_SHARED_SECRET` need 32+ characters with some variety, and every key in the table above
  must be set.
- **`docker compose` says a variable is not set.** The `:?` in the compose file names it.
