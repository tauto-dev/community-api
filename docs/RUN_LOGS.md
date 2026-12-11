# Run log storage and live windows

> Editions: billing and VPN (connected network) sidecars exist in the SaaS edition only; everything else applies to both.

Run output is authoritative history, not a cache. Tenant migration
`f6fbdffa2524` adds `run_log_chunks` and a durable first-play timestamp used
for billing when the first PLAY banner is outside the live window.
Apply the tenant migration before deploying the new API (or use the existing
startup auto-migration mechanism). Downgrade deliberately refuses to drop logs.

## API contract

- `GET /api/v1/runs/{name}/logs` retains `logs`, `status`, `source`,
  `log_source`, and `termination_reason`; it adds `truncated: boolean`.
- `logs` is a **combined tail**, at most **262,144 UTF-8 bytes and 2,000
  lines**, not a per-container allowance. Earlier VPN output or event headers
  may consequently fall outside the window. No truncation marker is injected.
- `GET /api/v1/runs/{name}` returns the same bounded persisted tail in
  `data.stackTrace` and adds `data.logs_truncated`.
- `GET /api/v1/runs/{name}/logs/download` streams complete captured text with
  the same tenant authorization as run reads. It does not return JSON.
  Chunks are at most **65,536 UTF-8 bytes**; there is no complete-body buffer.
  Downloads close DB iterators on disconnect and have `Cache-Control: no-store`.
- A download is a finite snapshot of the rows present when streaming starts,
  not a never-ending log-follow stream. Download again for later output.
- `GET /api/v1/runs/{name}/logs/events` is a Server-Sent Events stream of
  `run_changed` events. Each event's data is the run's status and carries no
  log text: the client refetches `/logs`.
  - The first event is the current status. The stream ends after a terminal
    status, or at once with `missing` for an unknown run. A keepalive comment
    is sent every 15 s.
  - `write_live_state` publishes on Redis `run_logs:{ns}:{run}` only when the
    live log or the status changed, so an idle monitor poll is silent.
  - Each worker holds one pattern subscription (`run_log_event_broker`, the
    topology broker with another pattern). A slow client keeps only the
    latest event, which is enough because every event means "refetch".
  - The run page (`useRunLogs`) opens the stream while the run is live and
    the tab is visible. While the stream is open, polling drops to a safety
    net 5× slower, and it takes over again if the stream closes.

## Preservation and memory bounds

Main and VPN logs are read through non-preloaded Kubernetes HTTP responses.
Capture and downloads use bounded chunks, including arbitrary-length lines.
Each poll compares source prefixes against durable chunks and appends only
new bytes. A changed prefix starts another retained generation; earlier
captured generations remain downloadable with an explicit rotation marker.
Poll history is not retained in Python collections.

Run-row database locks serialize capture across replicas. Failed transactions
leave earlier committed output intact. Cluster events are paginated (32 per
Kubernetes response), archived with durable content-based deduplication, and
only a bounded event window is retained in memory. Redis writes contain only
the bounded live tail and its truncation flag. Reads also use `GETRANGE` so
oversized keys from older deployments are not loaded into API memory.

Legacy `runs.stackTrace` values are **not truncated or erased**. Live reads use
SQL substring windows and downloads use SQL substring chunks. On adoption,
existing persisted output is copied into the archive as a separately marked
section before new output is captured. Explicit run deletion still cascades
to its archive; no automatic archive retention policy is introduced.

The machine-only host-facts channel is excluded from human logs and handled
separately in bounded records. Malformed oversized fact records are rejected
with a warning; ordinary long user-output lines are never discarded.

## Operational limits

Final capture runs before job cleanup, but its failure only costs output:
cleanup (`tenant/services/run_cleanup.py`) always revokes the VPN credential,
deletes the run's ConfigMap and Secrets, releases the `tauto.io/log-archive`
finalizer and deletes the Job. A failed capture logs
`run.final_log_capture_failed` and adds a visible
`[Tauto · Output incomplete]` notice to the run's output — nothing retries a
finished run, so keeping its resources "for a retry" meant leaking its Secrets
(VPN config included) forever. Runs the reconciler force-fails are cleaned the
same way unless a live monitor still owns them. Finished Jobs also carry
`ttlSecondsAfterFinished: 86400` as a safety net.

Reading order: output, then all cluster events under one `Cluster events:`
header in time order, then notices, then one outcome line
(`[Tauto · Run succeeded]` / `[Tauto · Run failed] …`) for runs that ended
on their own — abnormal endings carry their termination notice instead.

### Lifecycle log events

Every per-run API log event is `run.<event>` with `run_name` and `namespace`
(bound automatically in the monitor and cancel threads). The happy path:
`run.submitted` → `run.monitor_started` → `run.finished` (`status`,
`termination_reason`, `duration_s`) → `run.cleanup_completed`
(`logs_captured`, `failed` — the list of teardown steps that failed; warning
level when non-empty). Abnormal paths: `run.cancel_requested`, `run.timed_out`,
`run.cluster_lost`, `run.monitor_crashed`, `run.force_failed`,
`run.submit_crashed`, `run.preflight_failed`. Loki:
`{service_name="tauto-tenant"} | json | run_name="<job>"`.

The archive preserves everything successfully captured, including prior
rotations. It cannot recover output Kubernetes rotated, removed, or lost
before capture. On cancellation, a still-running pod can emit bytes between
the final read and deletion; strict stop-time completeness requires a separate
stop-and-retain pod/finalizer protocol. Do not describe this as a zero-loss
replacement for a cluster-level durable logging system.

DB storage grows with authoritative output. Re-reading and comparing a large
source each poll trades bounded API memory for Kubernetes bandwidth and DB
queries; it is not an incremental Kubernetes cursor protocol.
