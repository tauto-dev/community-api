"""Drift reports: a check run's recap compared with the previous check run's."""

import pytest

from tenant.models.Play import Play
from tenant.models.Run import Run
from tenant.models.RunHostResult import RunHostResult
from tenant.services.drift import compare_hosts, drift_report

pytestmark = pytest.mark.unit


def _row(host, changed=0, tasks=(), failed=0, unreachable=0):
    return RunHostResult(
        run_id=0,
        host=host,
        changed=changed,
        failed=failed,
        unreachable=unreachable,
        changed_tasks=list(tasks),
    )


def _states(hosts):
    return {h.host: h.state for h in hosts}


def test_compare_classifies_each_host():
    baseline = [_row("a", 1), _row("b", 2), _row("c"), _row("gone", 3)]
    current = [_row("a", 1), _row("b"), _row("c", 1), _row("d"), _row("e", unreachable=1)]

    hosts = compare_hosts(current, baseline)

    assert _states(hosts) == {
        "a": "ongoing",
        "b": "resolved",
        "c": "new",
        "d": "clean",
        "e": "failed",
    }


def test_compare_lists_tasks_added_and_gone():
    baseline = [_row("web", 2, ["template nginx.conf", "copy motd"])]
    current = [_row("web", 2, ["template nginx.conf", "install curl"])]

    (web,) = compare_hosts(current, baseline)

    assert web.tasks == ["template nginx.conf", "install curl"]
    assert web.tasks_added == ["install curl"]
    assert web.tasks_gone == ["copy motd"]
    assert web.baseline_changed == 2


def test_compare_without_baseline_marks_drift_as_new():
    hosts = compare_hosts([_row("web", 1, ["x"]), _row("db")], None)

    assert _states(hosts) == {"web": "new", "db": "clean"}
    assert hosts[0].baseline_changed is None
    assert hosts[0].tasks_added == ["x"]


def _run(db, name, play, *, check=True, status="succeeded", hosts=()):
    run = Run(name=name, play=play, status=status, check_mode=check)
    db.add(run)
    db.flush()
    for host, changed in hosts:
        db.add(RunHostResult(run_id=run.id, host=host, changed=changed))
    db.flush()
    return run


def test_report_uses_the_previous_check_run_of_the_same_play(tenant_db):
    play, other = Play(name="site"), Play(name="other")
    tenant_db.add_all([play, other])
    _run(tenant_db, "old-check", play, hosts=[("web", 0)])
    _run(tenant_db, "baseline", play, status="failed", hosts=[("web", 1)])
    _run(tenant_db, "apply", play, check=False, hosts=[("web", 5)])
    _run(tenant_db, "cancelled", play, status="cancelled", hosts=[("web", 0)])
    _run(tenant_db, "no-results", play)
    _run(tenant_db, "other-play", other, hosts=[("web", 0)])
    current = _run(tenant_db, "now", play, hosts=[("web", 0)])

    report = drift_report(tenant_db, current)

    assert report.baseline_run == "baseline"
    assert _states(report.hosts) == {"web": "resolved"}
    assert (report.drifted, report.new, report.resolved) == (0, 0, 1)


def test_report_is_none_for_apply_runs(tenant_db):
    play = Play(name="site")
    tenant_db.add(play)
    run = _run(tenant_db, "apply", play, check=False, hosts=[("web", 1)])

    assert drift_report(tenant_db, run) is None


def test_first_check_run_has_no_baseline(tenant_db):
    play = Play(name="site")
    tenant_db.add(play)
    run = _run(tenant_db, "first", play, hosts=[("web", 2), ("db", 0)])

    report = drift_report(tenant_db, run)

    assert report.baseline_run is None
    assert (report.drifted, report.new) == (1, 1)
