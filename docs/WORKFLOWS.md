# Workflows and approvals

> Editions: billing and the email channel exist in the SaaS edition only; the community edition notifies by webhook and Slack.

A **workflow** is a graph of steps. A step either runs a play, with its own
launch options, or is an **approval** that waits for a person. Links between
steps carry a condition:

| Condition | Follows when the step before it |
|---|---|
| `success` | succeeded, or was approved |
| `failure` | failed, was denied, or timed out |
| `always` | either of the above |

The code lives in three files:

- Models: `tenant/models/Workflow.py`.
- Saving a graph: `tenant/services/workflow_graph.py`.
- Engine: `tenant/services/workflow_engine.py`.

## Graph

`Workflow.graph` is one JSON document: `{"nodes": [...], "edges": [...]}`.

Saving checks the graph and refuses it with a 422 when:

- two nodes share a key;
- a link names an unknown node, links a node to itself, or is duplicated;
- the links make a loop;
- a play step names an unknown play;
- an approval step has a play;
- a play step's launch options break the play's launch locks or its survey;
- there are more than 100 nodes.

Play steps are stored by `play_id`, so renaming a play keeps the workflow
working. A step's launch options are stored RunOverrides, with secret survey
answers sealed. Sending a masked secret back on save keeps the stored one, as
for schedules (`docs/SURVEYS.md`). Changing the play's survey asks for the
answers of the steps it would break before the play saves (`docs/SURVEYS.md`,
"Saved launches").

## Running

A launch copies the graph into a `WorkflowRun` and creates one
`WorkflowNodeRun` per node, all `pending`. Each play step becomes an ordinary
run: its `runnedBy` is `workflow:<run>`, and it counts toward billing like any
other run.

`advance()` is the only code that moves nodes along:

- A node with no incoming link starts at launch.
- Another node starts as soon as one finished parent's link matches. Nodes
  are not joined: any matching parent is enough.
- A node whose parents all finished without a match is `skipped`.
- The run **fails** if a step failed, was denied or timed out with no
  `failure` or `always` link out of it. Otherwise it **succeeds** once nothing
  is left to run.
- An approval step waits in `awaiting_approval`, and the run's status is
  `awaiting_approval` too. A step with `approval_timeout_minutes` becomes
  `timed_out` after that time.

`advance()` is idempotent and safe across replicas. Each start is claimed
with `UPDATE ... WHERE status = 'pending'`, and the node runs are unique per
`(workflow_run_id, node_key)`. Several things call it:

- the launch;
- an approval decision;
- `on_run_finished`, called from `persist_run_state` when a step's play run
  ends, on a small thread pool;
- the schedule sweep (`advance_active_workflows`), every tick, for approval
  timeouts and lost hooks.

A node stuck in `launching` for 10 minutes, because the process died
mid-launch, fails.

Cancelling a run stops it: no new step starts, the play runs of its running
steps are cancelled, and every unfinished step becomes `cancelled`.

### Started by a push

An inbound webhook (`tenant/services/inbound_webhooks.py`) can start a
workflow. The run keeps the push in `WorkflowRun.trigger`, and every play step
gets it the way a play started by a webhook does (`push_launch`):

- the `tauto_webhook_{provider,event,ref,branch,sha,repository}` extra vars,
  under the step's own extra vars (a step's value wins). A play that locks
  extra vars gets none;
- the pushed commit, checked out instead of the project's branch head, only
  for steps whose project is the pushed repository. The other steps run their
  project's branch.

## API and permissions

| Route | Permission |
|---|---|
| `GET/POST/DELETE /api/v1/workflows[/{name}]` | `workflows` |
| `POST /api/v1/workflows/{name}/launch` | `runs: w`, as for running a play |
| `GET /api/v1/workflow-runs[/{name}]` | `workflows: r` |
| `POST /api/v1/workflow-runs/{name}/cancel` | `runs: w` |
| `POST /api/v1/workflow-runs/{name}/approvals/{key}` with `{"decision": "approve"\|"deny"}` | `approvals: w` |

`approvals` is its own permission, so the people who run a workflow need not
be the ones who let it go on. Migration `90c8f7942946` gives `workflows` and
`approvals` (rwd) to existing admin roles. New namespaces get them from
`root/defaults.py`, and the user role gets `workflows: rw`.

Launching, cancelling and every decision are written to the audit log.

## Notifications

A notification target with the `approval_pending` event gets a message each
time a step starts waiting. Webhooks receive
`{"event": "approval.pending", "approval": {workflow, workflow_run, step, url}}`,
signed like run events. Slack gets a text message, and email uses the
`approval_pending.html` template.

A step or a schedule that **can't start** its run (the play was deleted, runs
are blocked by billing, a stored survey answer no longer fits) creates no run,
so no `run.failed` goes out for it. Targets with the `failed` event get a
`launch.failed` message instead: webhooks receive
`{"event": "launch.failed", "launch": {kind, name, message, url}}` (kind
`workflow` or `schedule`), Slack a text message, email the
`launch_failed.html` template (`notify_launch_failed`,
`tenant/services/run_notifications.py`). A run that starts and then fails
notifies as usual, not twice.

## Limits

- The run page refreshes by polling (3 s), not over SSE.
- There are no workflow schedules, nested workflows or "all parents" joins.
- The editor is a list of steps and links with a graph preview, not a
  drag-and-drop canvas.
