# Database Migrations CLI

Tauto uses **Alembic** for schema migrations, managed through two dedicated CLIs — one for the **root** (control-plane) database and one for **tenant** (per-namespace) databases.

> **No manual Alembic scripts needed.** The CLI auto-generates migration files from your SQLAlchemy model changes.

---

## Quick Reference

| Task           | Root                                            | Tenant                                                 |
| -------------- | ----------------------------------------------- | ------------------------------------------------------ |
| Full workflow  | `uv run python -m root.cli db evolve "message"` | `uv run python -m tenant.cli db evolve "message"`      |
| Check status   | `uv run python -m root.cli db status`           | `uv run python -m tenant.cli db status`                |
| Apply pending  | `uv run python -m root.cli db upgrade`          | `uv run python -m tenant.cli db upgrade`               |
| Roll back      | `uv run python -m root.cli db downgrade`        | `uv run python -m tenant.cli db downgrade --db <name>` |
| Show history   | `uv run python -m root.cli db history`          | `uv run python -m tenant.cli db history`               |
| Diagnose & fix | `uv run python -m root.cli db repair`           | `uv run python -m tenant.cli db repair`                |

---

## Architecture

```bash
Root API (port 5050)          Tenant API (port 5055)
       │                              │
  root database                 N tenant databases
  (control-plane)               (one per namespace)
       │                              │
  migrations/root/              migrations/tenant/
  (shared revision chain)       (shared revision chain,
                                 applied to all tenants)
```

- **Root** manages a single database (`tauto` by default) containing users, namespaces, invitations, and tokens.
- **Tenant** manages one database per namespace. All tenant databases share the same schema and revision chain.

---

## Commands

### `evolve` — The recommended single command

Handles the full lifecycle: **check → upgrade lagging DBs → generate revision → preview → apply → verify**.

```bash
# Interactive (prompts before applying)
uv run python -m tenant.cli db evolve "add environment to hosts"

# Non-interactive (CI/CD)
uv run python -m tenant.cli db evolve "add environment to hosts" --yes

# Create revision only, don't apply
uv run python -m tenant.cli db evolve "add environment to hosts" --dry-run

# Compare against a specific live tenant DB instead of a pristine one
uv run python -m tenant.cli db evolve "add environment to hosts" --db mytenant
```

**Which database does it compare against?** By default, none of yours: `evolve`
builds a throwaway database from the migration chain, diffs the models against
that, and drops it. Autogenerate's question is "how do the models differ from
what the migrations produce", and only a database the migrations alone produced
can answer it.

Passing `--db` compares against a live tenant instead. It warns, because that
database's own drift is then written into the revision — and the revision is
applied to *every* tenant, including ones that were already correct. Use it only
when comparing against real drift is the actual intent.

Root equivalent:

```bash
uv run python -m root.cli db evolve "add tokens table" --yes
```

**What `evolve` does step by step:**

1. Discovers all tenant databases (or connects to root DB)
2. Ensures all databases are at the latest revision (auto-upgrades lagging ones)
3. Compares your SQLAlchemy models against a pristine schema built from the chain
4. Generates a migration script (filtering out harmless nullable drift)
5. Previews the changes, flagging any destructive operations
6. Applies the migration to all databases
7. Verifies all databases are at the new head

### `status` — Check migration state

```bash
uv run python -m tenant.cli db status              # All tenants
uv run python -m tenant.cli db status --db admin   # Specific tenant
uv run python -m tenant.cli db status --json       # JSON output
uv run python -m root.cli db status
```

### `upgrade` — Apply pending migrations

```bash
uv run python -m tenant.cli db upgrade             # All tenants to head
uv run python -m tenant.cli db upgrade --db admin  # Specific tenant
uv run python -m tenant.cli db upgrade --rev a1b2  # To specific revision
uv run python -m root.cli db upgrade
```

### `downgrade` — Roll back

```bash
uv run python -m tenant.cli db downgrade --db admin           # Roll back 1 step
uv run python -m tenant.cli db downgrade --db admin --rev base # Roll back to base
uv run python -m root.cli db downgrade --yes
```

### `revision` — Create a migration script only

```bash
uv run python -m tenant.cli db revision "add foo column"
uv run python -m tenant.cli db revision "add foo" --empty      # Empty revision
uv run python -m tenant.cli db revision "add foo" --no-filter   # Keep nullable drift
```

### `plan` — Preview schema diff without creating anything

```bash
uv run python -m tenant.cli db plan
uv run python -m tenant.cli db plan --db admin
uv run python -m root.cli db plan
```

### `history` — Show revision chain

```bash
uv run python -m tenant.cli db history
uv run python -m root.cli db history
```

### `repair` — Diagnose and auto-fix issues

Detects: missing databases, orphan revision stamps, databases behind head, missing alembic_version tables.

```bash
uv run python -m tenant.cli db repair
uv run python -m tenant.cli db repair --yes   # Auto-fix without prompts
```

**"Has tables but no alembic_version" is reported, never auto-fixed.** Stamping
such a database to head asserts its schema is current instead of verifying it —
and if those tables came from anywhere other than the chain, the skipped
revisions are never applied and the gap becomes permanent and invisible. Compare
it against a pristine database first (`db plan`, or a scratch DB at head), then
stamp deliberately if the schemas really do match.

### `stamp` — Manually set revision marker

```bash
uv run python -m tenant.cli db stamp --db admin --rev head
uv run python -m tenant.cli db stamp --db admin --rev head --purge
```

### `discover` — List tenant databases

```bash
uv run python -m tenant.cli db discover
```

### `init` — Initialize a new tenant database

```bash
uv run python -m tenant.cli db init --db new_tenant
```

---

## Auto-Migration on Startup

Both APIs support automatic migration on startup via the `AUTO_MIGRATE` environment variable:

```bash
AUTO_MIGRATE=true
```

When enabled:

- **Root API** runs `upgrade` on the root database at startup
- **Tenant API** discovers all tenant databases and runs `upgrade` on each

This ensures schema changes are applied across all existing databases whenever the API is restarted or redeployed — no manual CLI step required.

Set this in your `dev.env`, Docker Compose, or Kubernetes deployment:

```env
# root/dev.env or tenant/dev.env
AUTO_MIGRATE=true
```

---

## Typical Workflow

### Adding a new column to a tenant model

1. Edit the SQLAlchemy model (e.g., add `environment` field to `Host`)
2. Run:

    ```bash
    uv run python -m tenant.cli db evolve "add environment to hosts" --yes
    ```

3. Done. The migration script is created and applied to all tenant databases.

### With auto-migrate enabled (simplest)

1. Edit the SQLAlchemy model
2. Restart the API — `AUTO_MIGRATE=true` applies the schema change automatically

> **Note:** Auto-migrate runs `upgrade` only. To auto-generate the migration script from model changes, you still need `evolve` once. After the revision file exists, `AUTO_MIGRATE` handles applying it to all databases on subsequent restarts.

---

## Root vs Tenant — Key Differences

|                   | Root                        | Tenant                        |
| ----------------- | --------------------------- | ----------------------------- |
| Databases         | 1 (control-plane)           | N (one per namespace)         |
| Models            | `root/models/`              | `tenant/models/`              |
| Migration scripts | `migrations/root/versions/` | `migrations/tenant/versions/` |
| CLI module        | `uv run python -m root.cli` | `uv run python -m tenant.cli` |
| `--db` flag       | Not needed                  | Optional (defaults to all)    |
| `upgrade` scope   | Single DB                   | All discovered tenants        |

---

## Drift Filtering

The CLI automatically filters **nullable-only drift** — minor divergences between ORM declarations and database state that are common on legacy tables. These produce harmless `ALTER COLUMN` operations that would fail if existing rows contain NULLs.

- Enabled by default on `evolve` and `revision`
- Disable with `--no-filter`
- View raw drift with `db plan`

---

## Troubleshooting

| Symptom                        | Fix                                                           |
| ------------------------------ | ------------------------------------------------------------- |
| "Database not found"           | `python -m tenant.cli db init --db <name>`                    |
| "Orphan revision" stamp        | `python -m tenant.cli db repair --yes`                        |
| Behind head after deploy       | `python -m tenant.cli db upgrade` or set `AUTO_MIGRATE=true`  |
| Empty revision generated       | Models match the DB — nothing to migrate                      |
| Migration with destructive ops | Review carefully; `evolve` warns about DROP/REMOVE operations |
