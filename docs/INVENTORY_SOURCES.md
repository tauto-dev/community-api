# Inventory sources (dynamic inventory)

> Editions: connected networks (VPN sidecars) and billing exist in the SaaS edition only.

An inventory can have one **source**: a cloud inventory plugin that lists the
machines of a cloud account. A **sync** runs the plugin in a runner pod and
stores what it found. When a play runs on that inventory, the synced hosts sit
next to the inventory's own hosts.

| Plugin | Credential type | Collection |
|---|---|---|
| `aws_ec2` | `aws` | `amazon.aws` |
| `azure_rm` | `azure` | `azure.azcollection` |
| `gcp_compute` | `gcp` | `google.cloud` |
| `vmware_vm_inventory` | `vmware` | `community.vmware` |

## API

All of these are nested under the inventory, so the `inventories` permission
covers them.

- `GET|POST|DELETE /api/v1/inventories/{name}/source`: read, create or
  replace, and delete the source. The body is a JSON `InventorySourceIn`:
  `plugin`, `config` (YAML plugin options), `credential`, `host_credential`,
  `cron`, `timezone` and `enabled`. Saving re-arms the schedule from now.
- `POST /api/v1/inventories/{name}/source/sync`: start a sync now (202, with
  the name of the sync run). It shares the launch abuse limit with play runs.
- `GET /api/v1/inventories/{name}/source/hosts?page=&page_size=`: the hosts
  from the last sync, read-only.

## How a sync works

1. A sync is a `Run` with `kind = "inventory_sync"`, `inventory_source_id` set
   and no play. It uses the same machinery as a play run: runner, Job, monitor,
   log capture and cleanup. It shows in the runs list like any other run.
2. The pod gets one Secret, `{job}-source`, mounted at `/home/ansible/source`.
   It holds the plugin file `<plugin>.yml` (the saved options, with `plugin:`
   always set by the server), one `env.<NAME>` file per credential variable,
   and `gcp.json` for Google. The script exports the env files and runs
   `ansible-inventory --list --export`. Which credential column holds which
   value is in `tenant/services/cloud_credentials.py`.
3. The pod prints the JSON as base64 slices on machine lines
   (`TAUTO_INVENTORY <seq> <slice>`, then `TAUTO_INVENTORY END <count>`). Log
   capture archives them under `9-inventory:*` sources, which are kept out of
   the human log, the same way host facts are.
4. When the run ends, `persist_synced_inventory` puts the slices back
   together and stores them on the source as `snapshot`, with `host_count` and
   `synced_at`. A sync that failed, or that is missing a slice, only sets
   `last_error`, and the previous snapshot stays. Only the sync launched last
   can write: launching stamps `last_sync_run_name`, so an older sync that
   finishes late changes nothing.
5. Scheduled syncs fire from the schedule sweep (`fire_due_inventory_syncs`).
   They use the same conditional `UPDATE … WHERE next_sync_at = <seen>` claim
   as play schedules, so each tick starts once across replicas.

## Through a connected network (SaaS only)

A source can name a `connected_network` (`InventorySourceIn.connected_network`),
for an account that is only reachable on a private network, like an on-site
vCenter. The sync pod then gets the same VPN sidecar as a play run
(`build_vpn_attachment`, see the connected networks guide):

- The network is reserved like a play's: a WireGuard network carries one run at
  a time, and a sync holds it too. `active_runs_on_network` counts active syncs
  through their source, because syncs record no resource snapshot.
- The ephemeral key is minted before any Kubernetes resource exists, and its
  Secrets are created next to `{job}-source`.
- The script waits for the tunnel (`vpn_wait_command`, shared with play runs)
  before `ansible-inventory` runs, and fails closed if the sidecar does.
- The VPN key is revoked at cleanup: `_lookup_vpn_cleanup_info` finds a sync's
  network through its source when the run has no play.

WireGuard and OpenVPN route the pod's traffic in the kernel, so the plugin needs
nothing. Tailscale's sidecar runs in userspace: tailscaled also listens as an
HTTP CONNECT proxy on `127.0.0.1:1056` (`--outbound-http-proxy-listen`,
`http_proxy` on the attachment), and `sync_command` exports `HTTPS_PROXY` /
`HTTP_PROXY` for the AWS, Azure and GCP SDKs, plus `VMWARE_PROXY_HOST` /
`VMWARE_PROXY_PORT` for `vmware_vm_inventory` (pyVmomi ignores `HTTPS_PROXY`).
Tailnet names and IPs go through the tunnel; other hosts are dialed directly.
The play run's `--limit` and SSH SOCKS settings don't apply here.

## Running a play on a synced inventory

`build_inventory_artifacts` turns the snapshot (script-inventory format) into
the YAML-plugin JSON the run pod reads (`tenant/services/inventory_snapshot.py`):

- Each synced host is named the way the plugin names it.
- It connects over SSH with the source's host credential. Its key is written
  as `source-<id>.key`.
- The plugin's own host vars (`ansible_host` from `compose`, tags and so on)
  win over the credential's vars.
- A group that the static inventory also defines gets the hosts of both.

An inventory with no static hosts is valid as long as its snapshot has hosts.
A rerun uses the source's latest snapshot. Snapshots can be up to 20 MB, so
they are not pinned per run.

## Never billed, never announced

Sync runs are free. `_completion_metadata` forces `playbook_started = False`
for them, even when their logs were lost (`None` would stay billable). They
send no notifications and no launcher email: their result shows on the
inventory page.

## Limits

- **A separate image for syncs.** Syncs run in the ansible-cloud image, the
  `cloud` target of `docker/ansible-runner.Dockerfile`. It is the play image
  plus the cloud SDKs: boto3, google-auth, pyvmomi, and the azure collection's
  requirements. Play runs never pull it. Configure it with
  `ANSIBLE_CLOUD_IMAGE`; when that is unset, a sync fails with a 503 instead
  of running without SDKs.
  - Azure can't be trimmed: the collection's shared module imports about 46
    management SDKs at once, which is about 1 GB.
  - `azure-servicebus` and `azure-iot-hub` are left out: they need `uamqp`,
    which has no musl wheel.
- **Parse failures fail the sync.** The script sets
  `ANSIBLE_INVENTORY_UNPARSED_FAILED` and `ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED`.
  Without them, a bad credential exits 0 with no hosts.
- **Size.** Snapshots over 20 MB are refused (`MAX_SNAPSHOT_BYTES`). The hosts
  view is paged.
