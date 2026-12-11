# Drift and compliance reports

A play run in check mode (`--check`, ideally with `--diff`) changes nothing on
the hosts. A host that Ansible reports as `changed` has drifted from what the
playbook describes. Put such a run on a schedule and every run becomes a
compliance report.

## Setting one up

On the play page, add a schedule and turn on **Check mode** and **Diff mode**
in its run options (the schedule stores them as launch overrides). A play
saved with check mode works the same way, and so do manual, webhook and
workflow launches: `runs.check_mode` records the mode the job really ran in.

## What the run page shows

`GET /api/v1/runs/{name}` returns `drift` for check runs (`null` otherwise),
built by `tenant/services/drift.py` when the run is read. Nothing extra is
stored.

- **Baseline**: the previous run of the same play that also ran in check mode,
  finished `succeeded` or `failed`, and has per-host results. Apply runs and
  cancelled runs are skipped. The play's first check run has no baseline.
- **Host states**: `new` (drifted now, not before), `ongoing` (drifted both
  times), `resolved` (drifted before, compliant now), `failed` (failed or
  unreachable, so not known to be compliant) and `clean`. Hosts in the
  baseline only are left out: this run did not check them.
- **Tasks**: each host lists the tasks that would change it, with the ones
  that are new since the baseline marked and the ones that are gone struck
  through. The full `--diff` output stays in the run log.

Task names come from the runner's `tauto_facts` callback (`changed_tasks` in
its per-host line, capped at 50 names of 200 characters). They are the same
names the log's `TASK [...]` lines print. **Runner images built before this
change send no task names**: rebuild them, or the report shows counts only.

## Alerts

Notification targets can subscribe to the `drift` event. It fires for a check
run that reports at least one drifted host. A target that also wants the
run's outcome still gets one message. The webhook body gains a `drift` object
(`baseline_run`, `drifted`, `new`, `resolved`, `hosts`: host names only, no
task names).

## Host fact history

`host_facts` keeps each host's latest gathered facts. `host_fact_history`
keeps a row for each run whose facts differed from the previous snapshot
(`changes`: `[{key, before, after}]`), plus the first capture. `uptime_seconds`
is ignored, since it changes every time. Each host keeps its newest
`HOST_FACT_HISTORY_KEEP` rows (default 100). A run writes at most one row per
host (unique on host and run), so the monitor and the reconciler can both
persist a run safely.

`GET /api/v1/hosts/{name}/facts/history` (paginated, newest first) feeds the
host page's **System history** card.
