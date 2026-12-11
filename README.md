# Tauto

Self-hosted Ansible automation: projects, inventories, credentials, plays,
schedules, workflows and run history, behind a web UI and an API. This is the
community edition, licensed under the [GNU AGPL v3](LICENSE).

It runs as two FastAPI services plus the web front:

- **Root API** (`root/`): sign-in (password, TOTP, optional OIDC), users, invitations, tokens.
- **Tenant API** (`tenant/`): projects, credentials, hosts, inventories, plays, runs, workflows, roles.
- **Shared** (`shared/`): database, cache, security and observability code both use.

Plays run as Kubernetes jobs, so you need a cluster (k3s is enough).

## Self-hosting

Follow [`docs/self-hosting.md`](docs/self-hosting.md): prerequisites, cluster
access for the runners, `docker compose up`, and creating the first account
(the first user to register becomes the instance admin).

## Development

Run the APIs, the web app (the `community-app` repository) and a local cluster from source:
[`docs/development.md`](docs/development.md).

## Documentation

- [`docs/self-hosting.md`](docs/self-hosting.md): install, upgrade, back up, recover.
- [`docs/development.md`](docs/development.md): run everything locally, checks before a pull request.
- Feature guides: [surveys](docs/SURVEYS.md), [workflows](docs/WORKFLOWS.md),
  [inventory sources](docs/INVENTORY_SOURCES.md), [secret stores](docs/SECRET_STORES.md),
  [drift reports](docs/DRIFT_REPORTS.md), [run logs](docs/RUN_LOGS.md), [MCP](docs/MCP_GUIDE.md),
  [database migrations](docs/MIGRATIONS_CLI.md).

## Contributing and security

- [`CONTRIBUTING.md`](CONTRIBUTING.md): how to send a change, and the CLA.
- [`SECURITY.md`](SECURITY.md): how to report a vulnerability privately.
- [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md)
