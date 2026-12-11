# MCP Guide

> Editions: the billing gate exists in the SaaS edition only; in the community edition the consent page has one workspace to pick.

Tauto exposes an [MCP](https://modelcontextprotocol.io) server so AI clients
(Claude Code, Claude Desktop, Cursor, VS Code, ...) can list, inspect and run
playbooks on a user's behalf.

## How it fits together

| Piece | Where | What it does |
|---|---|---|
| MCP endpoint | Tenant API, `POST /mcp` (Streamable HTTP, stateless JSON) | Tools; each call replays the caller's token against the matching REST route |
| Protected-resource metadata | Tenant API, `/.well-known/oauth-protected-resource/mcp` | Tells clients the Root API is the authorization server |
| Authorization server | Root API: `/.well-known/oauth-authorization-server`, `/register`, `/authorize`, `/token`, `/revoke` | OAuth 2.1 with Dynamic Client Registration and PKCE (MCP SDK routes) |
| Consent page | Front, `/authentication/mcp/consent` | The user picks a namespace and permissions (capped by their role) |

A grant is a normal API token row (`api_tokens.oauth_client_id` set). The
OAuth access token is a `tauto_…` API token valid for one hour. The client
refreshes it with a rotating refresh token. Tenant auth, RBAC, the billing gate
and request logs therefore work exactly as for any API token, and revoking the
token on the account page cuts the client off.

Every request is allowed only when **both** the token grant and the user's
*current* namespace role allow it. The grant is capped by the role at consent,
and a later role downgrade or removal from the namespace applies on the next
call, without revoking the token.

Short-lived OAuth state (pending logins: 10 min, authorization codes: 60 s,
single use) lives in Redis, so any replica can finish a flow. Registered
clients live in `oauth_clients`, encrypted with `FERNET_SECRET_KEY`.

## Tools

| Tool | REST route | Needs |
|---|---|---|
| `list_plays`, `get_play` | `GET /api/v1/plays[/{name}]` | `plays:read` |
| `run_play` | `POST /api/v1/plays/{name}/run` | `runs:write` |
| `list_runs`, `get_run`, `get_run_logs` | `GET /api/v1/runs[...]` | `runs:read` |
| `stop_run`, `rerun` | `POST /api/v1/runs/{name}/stop\|rerun` | `runs:write` |
| `list_projects`, `get_project` | `GET /api/v1/projects[...]` | `projects:read` |
| `list_inventories`, `get_inventory` | `GET /api/v1/inventories[...]` | `inventories:read` |
| `list_hosts`, `get_host` | `GET /api/v1/hosts[...]` | `hosts:read` |

`run_play`, `stop_run` and `rerun` are marked `destructiveHint`, so clients
ask for confirmation before calling them.

### Consent page

The user picks **one namespace**, then permissions in the same matrix as API
token creation: only resources their role covers there are listed, and levels
above their role are greyed out. The API rejects anything above the role (403),
like for any token (`root/services/api_token_issue.py`). The tools only use
plays, runs, projects, inventories and hosts.

On every call the token's permissions are intersected with the user's
**current role** in that namespace (`tenant/utils/auth_api_token.py`). If the
role loses hosts read, the assistant can't read hosts, whatever the connection
allows. Denials say whether the role or the connection blocked the call.

One connection works in one namespace. For another namespace, add a second
connection to the same URL under another name (e.g. `tauto-prod`).

### Changing access

Account → **API Tokens** → the MCP row → **Edit access** opens the same matrix
(`PUT /api/v1/tokens/{id}`). Changes apply on the assistant's next call; no
re-login. Revoke the row to disconnect it entirely.

## Connecting a client

The account page (API Tokens section) shows these snippets with the right URL.

Claude Code:

```bash
claude mcp add --transport http tauto https://<tenant-host>/mcp
# then in Claude Code: /mcp → tauto → Authenticate
```

Cursor / VS Code / Claude Desktop (MCP config file):

```json
{ "mcpServers": { "tauto": { "type": "http", "url": "https://<tenant-host>/mcp" } } }
```

Headless or CI, with an API token that has `plays`/`runs` permissions:

```bash
claude mcp add --transport http tauto https://<tenant-host>/mcp \
  --header "Authorization: Bearer tauto_..."
```

## Configuration

| Variable | Service | Purpose |
|---|---|---|
| `EXTERNAL_URL` | Root API | OAuth issuer URL (must be HTTPS outside localhost) |
| `FRONTEND_URL` | Root API | Base of the consent page URL |
| `TENANT_EXTERNAL_URL` | Tenant API | Public base of the `/mcp` resource |
| `ROOT_EXTERNAL_URL` | Tenant API | Authorization server advertised to clients (= root `EXTERNAL_URL`) |
| `MCP_SERVER_URL` | Front (optional) | MCP URL shown on the account page; defaults to `TENANT_API_URL/mcp` |

`/mcp` and the OAuth endpoints are CSRF-exempt: they authenticate with bearer
tokens, PKCE or client credentials, never cookies. The OAuth endpoints are rate
limited per IP (`/register`: 20 per hour).

## Limits

- Refresh tokens do not expire; a connection lasts until it is revoked.
- Browser-based clients (such as MCP Inspector) call `/token` cross-origin and
  need their origin in `CORS_ALLOW_ORIGINS`. CLI clients do not.
- No MCP resources or prompts yet, and no create/update/delete tools.
