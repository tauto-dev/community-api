# Tauto API: notes for coding agents

Tauto is self-hosted Ansible automation. This repository holds its two FastAPI services, community
edition, licensed AGPL v3. The web app lives in the separate `community-app` repository.

Read [`README.md`](README.md) first, then [`CONTRIBUTING.md`](CONTRIBUTING.md) for how a change is
merged.

## Layout

```text
root/        Root API (port 5000): sign-in, users, invitations, tokens, the workspace
tenant/      Tenant API (port 5001): projects, credentials, hosts, inventories, plays, runs, workflows, roles
shared/      database, cache, middleware, security and observability code both APIs use
migrations/  one Alembic chain per database: root/ and tenant/
tests/       pytest: unit/ (no services needed) and integration/
docker/      compose.yaml for local Postgres and Redis, the API and Ansible runner Dockerfiles
deploy/      the self-hosting compose file and its .env.example
openapi/     the API schemas the web app generates its types from
docs/        self-hosting, development and feature guides
```

Plays run as Kubernetes jobs, so playbook runs need a cluster (kind or k3s).

## Commands

```bash
uv sync
docker compose -f docker/compose.yaml up -d database redis
uv run ruff check . && uv run ruff format --check .
uv run mypy root tenant shared migrations
TAUTO_EDITION=community uv run pytest tests/unit tests/test_permissions.py
```

Full local setup (env files, both APIs, the web app, a cluster): [`docs/development.md`](docs/development.md).
CI runs lint, format, types and tests (`.github/workflows/ci.yml`); keep them green.

## Rules

- Thin route handlers. Business logic lives in each API's `services/`, cross-cutting code in
  `shared/`, never copied between `root/` and `tenant/`.
- The root database is the control plane; each workspace has its own tenant database. Tenant routes
  need the right `namespace` context.
- A model change ships with its migration: `uv run python -m root.cli db evolve "describe change"`
  (or `tenant.cli`). Never edit generated migration history by hand.
- Every API runs as several replicas: no state shared through process memory. Background work takes
  a database advisory lock or is idempotent; read-modify-write is one conditional `UPDATE`, a unique
  constraint, or a lock.
- Settings come from `shared.settings` and the `shared.env` helpers, never `os.getenv` with a local
  default.
- Logging: `shared.observability.logging.get_logger`, stable event names, no `print()`.
- Never log or return decrypted secrets, tokens or credential material. Changes to sign-in, tokens,
  SSO or encryption come with a test for the failure path.
- Pydantic v2 and SQLAlchemy 2 typed models. No broad `except` that swallows a real failure.

## Pull requests

- Small and focused, one change each. Open an issue first for anything large.
- Conventional commit subjects in plain words, for example `fix: reject empty host pattern`.
- Contributors sign the CLA ([`CLA.md`](CLA.md)); a bot asks on the first pull request.
- Report vulnerabilities privately, as [`SECURITY.md`](SECURITY.md) says, never in an issue.
