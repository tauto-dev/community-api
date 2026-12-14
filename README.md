<div align="center">

# Tauto

**Self-hosted Ansible automation, with a web UI and an API.**

Projects, inventories, credentials, plays, schedules, workflows and run history, in one place.

[![License: AGPL v3](https://img.shields.io/badge/license-AGPL%20v3-blue.svg)](LICENSE)
[![CI](https://github.com/tauto-dev/community-api/actions/workflows/ci.yml/badge.svg)](https://github.com/tauto-dev/community-api/actions/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB.svg?logo=python&logoColor=white)](.python-version)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688.svg?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![GitHub stars](https://img.shields.io/github/stars/tauto-dev/community-api?style=social)](https://github.com/tauto-dev/community-api/stargazers)

[Self-hosting](docs/self-hosting.md) · [Development](docs/development.md) · [Web app](https://github.com/tauto-dev/community-app) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

</div>

> [!TIP]
> **Rather not run it yourself?** Tauto Cloud is the managed version: hosted runners, SSO,
> billing by the minute, nothing to install. See [tauto.dev](https://tauto.dev).

This repository is the API of the **community edition**: the two FastAPI services the web app
([`community-app`](https://github.com/tauto-dev/community-app)) talks to.

## Features

- **Projects and plays**: Git repositories of playbooks, run on demand, on a schedule, or from a webhook.
- **Inventories**: static hosts and groups, or synced from AWS, Azure, Google Cloud and VMware.
- **Credentials**: SSH keys, passwords, Git and Vault secrets, encrypted at rest, never sent back.
- **Workflows**: chain plays with conditions and approval steps.
- **Surveys**: ask for extra variables at launch, with types and checks.
- **Run history**: live logs, per-host results and drift reports.
- **Access control**: roles and permissions, TOTP, optional OIDC single sign-on, API tokens.
- **MCP server**: let an AI assistant list and launch your plays.

## Quick start

Plays run as Kubernetes jobs, so you need a cluster (k3s is enough), Docker and Docker Compose.

```bash
git clone https://github.com/tauto-dev/community-api.git
cd community-api
cp deploy/.env.example deploy/.env   # then fill it in
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d
```

The full guide, with cluster access for the runners and the first account (the first user to
register becomes the instance admin), is [`docs/self-hosting.md`](docs/self-hosting.md).

## How it fits together

| Part | What |
|---|---|
| **Root API** (`root/`, port 5000) | Sign-in (password, TOTP, optional OIDC), users, invitations, tokens |
| **Tenant API** (`tenant/`, port 5001) | Projects, credentials, hosts, inventories, plays, runs, workflows, roles |
| **Shared** (`shared/`) | Database, cache, security and observability code both APIs use |
| **Web app** ([`community-app`](https://github.com/tauto-dev/community-app)) | The Next.js interface |

## Documentation

- [Self-hosting](docs/self-hosting.md): install, upgrade, back up, recover.
- [Development](docs/development.md): run everything from source, checks before a pull request.
- Guides: [surveys](docs/SURVEYS.md), [workflows](docs/WORKFLOWS.md),
  [inventory sources](docs/INVENTORY_SOURCES.md), [secret stores](docs/SECRET_STORES.md),
  [drift reports](docs/DRIFT_REPORTS.md), [run logs](docs/RUN_LOGS.md), [MCP](docs/MCP_GUIDE.md),
  [database migrations](docs/MIGRATIONS_CLI.md).

## Community edition or Tauto Cloud

The community edition is complete and free: one workspace, your own cluster, your own data.
Tauto Cloud adds managed runners, several workspaces, SSO with SCIM provisioning and e-mail
notifications. Compare them on [tauto.dev](https://tauto.dev).

## Contributing

Bug reports, fixes and small features are welcome. Read [`CONTRIBUTING.md`](CONTRIBUTING.md)
first: pull requests need a signed [CLA](CLA.md), and are re-applied in the maintainers' repository.

Report vulnerabilities privately, as [`SECURITY.md`](SECURITY.md) explains. Everyone here follows
the [Code of Conduct](CODE_OF_CONDUCT.md).

## Contributors

<a href="https://github.com/tauto-dev/community-api/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=tauto-dev/community-api" alt="Contributors" />
</a>

## Star history

<a href="https://star-history.com/#tauto-dev/community-api&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=tauto-dev/community-api&type=Date&theme=dark" />
    <img alt="Star history chart" src="https://api.star-history.com/svg?repos=tauto-dev/community-api&type=Date" />
  </picture>
</a>

## License

[GNU Affero General Public License v3](LICENSE). Running a changed version as a network service
means offering its source to its users.
