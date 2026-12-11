"""
Drift reports for check-mode runs.

A play run with ``--check`` changes nothing; a host it reports as ``changed``
has drifted from what the playbook describes. Schedule such a run (check +
diff) and every run becomes a compliance report. This module compares a check
run's PLAY RECAP with the previous check run of the same play, so the report
also says what is new since then and what was fixed.

Computed when the run is read: everything it needs is already in
``run_host_results``, so nothing extra is stored.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import exists, select

# Finished runs whose recap means something: a cancelled run's is partial.
_BASELINE_STATUSES = ("succeeded", "failed")


@dataclass(frozen=True)
class HostDrift:
    host: str
    # "new" | "ongoing" | "resolved" | "failed" | "clean"
    state: str
    changed: int
    # None when there is no baseline, or the host was not in it
    baseline_changed: int | None
    tasks: list[str]
    tasks_added: list[str]
    tasks_gone: list[str]


@dataclass(frozen=True)
class DriftReport:
    baseline_run: str | None
    hosts: list[HostDrift]

    @property
    def drifted(self) -> int:
        return sum(h.changed > 0 for h in self.hosts)

    @property
    def new(self) -> int:
        return sum(h.state == "new" for h in self.hosts)

    @property
    def resolved(self) -> int:
        return sum(h.state == "resolved" for h in self.hosts)


def _state(row, before) -> str:
    if row.changed > 0:
        return "ongoing" if before is not None and before.changed > 0 else "new"
    # A host the check could not finish on is not known to be clean.
    if row.failed > 0 or row.unreachable > 0:
        return "failed"
    if before is not None and before.changed > 0:
        return "resolved"
    return "clean"


def compare_hosts(current: Iterable, baseline: Iterable | None) -> list[HostDrift]:
    """Classify each host of *current* (RunHostResult-like rows) against *baseline*.

    Hosts only in the baseline are left out: this run did not check them
    (another ``--limit``), so nothing can be said about them.
    """
    before_by_host = {row.host: row for row in baseline or ()}
    hosts = []
    for row in current:
        before = before_by_host.get(row.host)
        tasks = list(row.changed_tasks or [])
        before_tasks = list(before.changed_tasks or []) if before is not None else []
        hosts.append(
            HostDrift(
                host=row.host,
                state=_state(row, before),
                changed=row.changed,
                baseline_changed=before.changed if before is not None else None,
                tasks=tasks,
                tasks_added=[t for t in tasks if t not in before_tasks],
                tasks_gone=[t for t in before_tasks if t not in tasks],
            )
        )
    return hosts


def drift_report(session, run) -> DriftReport | None:
    """The drift report of *run*, or None when it is not a check run."""
    from tenant.models.Run import Run
    from tenant.models.RunHostResult import RunHostResult

    if not run.check_mode:
        return None

    def results(run_id: int) -> list:
        return list(
            session.scalars(
                select(RunHostResult)
                .where(RunHostResult.run_id == run_id)
                .order_by(RunHostResult.host)
            )
        )

    baseline = None
    if run.play_id is not None:
        baseline = session.scalars(
            select(Run)
            .where(
                Run.play_id == run.play_id,
                Run.check_mode.is_(True),
                Run.status.in_(_BASELINE_STATUSES),
                Run.id < run.id,
                exists().where(RunHostResult.run_id == Run.id),
            )
            .order_by(Run.id.desc())
            .limit(1)
        ).first()

    return DriftReport(
        baseline_run=baseline.name if baseline is not None else None,
        hosts=compare_hosts(results(run.id), results(baseline.id) if baseline else None),
    )
