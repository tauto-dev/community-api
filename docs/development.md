# Running Tauto from source

This guide is for contributors: the APIs, the web app and a local cluster, run from your
checkouts. To run Tauto on a server instead, follow [`self-hosting.md`](self-hosting.md).

Tauto is two repositories:

| Repository | What |
|---|---|
| `community-api` (this one) | Root API (`root/`, port 5000) and tenant API (`tenant/`, port 5001), FastAPI |
| `community-app` | Web app (`apps/tauto-app`, port 3000), Next.js |

Clone both next to each other.

## Prerequisites

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Node 22 and Yarn 1
- Docker
- For playbook runs only: [kind](https://kind.sigs.k8s.io/) or k3s, and `kubectl`

## 1. Postgres and Redis

```bash
docker compose -f docker/compose.yaml up -d database redis
```

Postgres listens on `127.0.0.1:5432` (user `root`, password `mysecretpassword`), and Redis on `127.0.0.1:6379`.
These are development values only.

## 2. Configure the APIs

Each API reads an untracked `dev.env` in its folder. Generate the shared secrets once:

```bash
openssl rand -hex 32        # SECRET_KEY
openssl rand -hex 32        # INTERNAL_SHARED_SECRET (the web app needs the same value)
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"   # FERNET_SECRET_KEY
```

`root/dev.env` and `tenant/dev.env` get the same values:

```bash
DEPLOYMENT_ENV=development
TAUTO_EDITION=community
FRONTEND_URL=http://localhost:3000
AUTO_MIGRATE=true
DB_USER=root
DB_PASSWORD=mysecretpassword
DB_HOST=127.0.0.1
DB_PORT=5432
ROOT_DB_NAME=tauto
REDIS_URL=redis://127.0.0.1:6379/0
SECRET_KEY=...
INTERNAL_SHARED_SECRET=...
FERNET_SECRET_KEY=...
```

Add the following to `root/dev.env` only:

```bash
TENANT_API_URL=http://localhost:5001
```

What the settings do:
- `DEPLOYMENT_ENV=development` allows the missing JWT keys and the non-`Secure` cookies a local setup needs.
- `AUTO_MIGRATE=true` creates and migrates the databases at start.
- At its first start, root creates the built-in `community` workspace through the tenant API, so start tenant first.

## 3. Start the APIs

```bash
uv sync
uv run uvicorn tenant.wsgi:app --reload --port 5001
uv run uvicorn root.wsgi:app --reload --port 5000      # second terminal
```

Both answer `GET /health`. The OpenAPI pages are at `http://localhost:5000/docs` and `http://localhost:5001/docs`.

## 4. Start the web app

In `community-app`:

```bash
yarn install
cp apps/tauto-app/.env.example apps/tauto-app/.env.local
```

Fill in `.env.local`:
- `ROOT_API_URL=http://localhost:5000`
- `TENANT_API_URL=http://localhost:5001`
- `INTERNAL_SHARED_SECRET`: the same value as the APIs
- `JWT_COOKIE_ENC_KEY`: generate it with `openssl rand -base64 32`

Then run `yarn dev`. Open http://localhost:3000 and register: the first account becomes the administrator.

## 5. Playbook runs (optional)

Runs are Kubernetes Jobs. Everything else works without a cluster.

1. **Create a cluster:** `kind create cluster`.
2. **Apply the runner permissions:** `kubectl apply -f deploy/runner-rbac.yml`.
3. **Read the service account token and CA,** as shown in [`self-hosting.md`](self-hosting.md) section 2. Put them in
   `tenant/dev.env` with the cluster address:
   - `K8S_DEFAULT_HOST`: `kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}'`
   - `K8S_DEFAULT_SA_TOKEN`
   - `K8S_DEFAULT_CA_CERT`
4. **Build the runner image and load it into kind.** Point `tenant/dev.env` at it, then restart the tenant API:

   ```bash
   docker buildx bake -f docker/docker-bake.hcl ansible --load
   docker images | grep community-ansible                              # find the tag it built
   kind load docker-image <image:tag>
   ```

   In `tenant/dev.env`:
   - `ANSIBLE_IMAGES=13=<image:tag>`: label, then image.
   - `RUNNER_IMAGE_CHECK=warn`: boots even when the image is missing, and fails the run instead.

## 6. Checks before a pull request

In this repository:

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy root tenant shared migrations
TAUTO_EDITION=community uv run pytest -n auto -q
```

Integration tests need the Postgres from step 1. They create and drop their own throwaway database:
`uv run pytest tests/integration -m integration`.

In `community-app`, `yarn ci` runs every check its CI runs.

Database changes go through the migration CLI; see [`MIGRATIONS_CLI.md`](MIGRATIONS_CLI.md).

## Feature guides

- [Surveys](SURVEYS.md): questions asked when a play runs.
- [Workflows](WORKFLOWS.md): chained plays, approvals, failure paths.
- [Inventory sources](INVENTORY_SOURCES.md): dynamic inventories from AWS, Azure, GCP and VMware.
- [Secret stores](SECRET_STORES.md): credentials read from Vault/OpenBao or AWS Secrets Manager.
- [Drift reports](DRIFT_REPORTS.md): check-mode runs that track configuration drift.
- [Run logs](RUN_LOGS.md): how run output is stored and streamed.
- [MCP](MCP_GUIDE.md): driving Tauto from an AI assistant.
