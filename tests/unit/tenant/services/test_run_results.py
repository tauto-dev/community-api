"""Per-host recap stats and the run's commit, parsed from tauto_facts lines."""

import base64
import json

import pytest

from tenant.services.host_facts import parse_host_facts
from tenant.services.run_results import parse_run_results

pytestmark = pytest.mark.unit


def _line(payload) -> str:
    return "TAUTO_HOST_FACTS " + base64.b64encode(json.dumps(payload).encode()).decode()


STATS = {
    "ok": 3,
    "changed": 2,
    "failures": 0,
    "unreachable": 0,
    "skipped": 1,
    "rescued": 0,
    "ignored": 1,
}


def test_parses_recap_stats_per_host_and_the_revision():
    logs = "\n".join(
        [
            "PLAY RECAP ****",
            "2026-11-02T10:00:00Z " + _line({"host": "10.0.0.1", "facts": {}, "stats": STATS}),
            _line({"host": "10.0.0.2", "facts": {}, "stats": {**STATS, "failures": 1}}),
            _line({"scm_revision": "0123456789abcdef0123456789abcdef01234567"}),
        ]
    )

    results, revision = parse_run_results(logs)

    assert results["10.0.0.1"] == {
        "ok": 3,
        "changed": 2,
        "failed": 0,
        "unreachable": 0,
        "skipped": 1,
        "rescued": 0,
        "ignored": 1,
    }
    assert results["10.0.0.2"]["failed"] == 1
    assert revision == "0123456789abcdef0123456789abcdef01234567"


@pytest.mark.parametrize(
    "logs",
    [
        None,
        "TAUTO_HOST_FACTS !!!notbase64!!!",
        _line(["not", "a", "dict"]),
        _line({"scm_revision": "not-a-sha; echo pwned"}),
        _line({"host": "web", "facts": {"distribution": "Ubuntu"}}),  # old runner: no stats
    ],
)
def test_ignores_malformed_or_foreign_lines(logs):
    assert parse_run_results(logs) == ({}, "")


def test_stats_only_lines_do_not_overwrite_host_facts():
    """A play with gather_facts: false emits empty facts; the snapshot must stay."""
    logs = _line({"host": "web", "facts": {}, "stats": STATS})

    assert parse_host_facts(logs) == []


def test_parses_changed_task_names_per_host():
    tasks = ["template nginx.conf", "restart nginx"]
    logs = _line({"host": "web", "facts": {}, "stats": STATS, "changed_tasks": tasks})

    results, _ = parse_run_results(logs)

    assert results["web"]["changed_tasks"] == tasks


def test_changed_tasks_are_sanitised():
    """Only strings survive, each capped, and the list is capped too."""
    junk = ["x" * 500, 3, None, *[f"t{i}" for i in range(80)]]
    logs = _line({"host": "web", "facts": {}, "stats": STATS, "changed_tasks": junk})

    tasks = parse_run_results(logs)[0]["web"]["changed_tasks"]

    assert tasks[0] == "x" * 200
    assert all(isinstance(t, str) for t in tasks)
    assert len(tasks) == 50


def test_old_runner_lines_carry_no_changed_tasks_key():
    """No key, so the upsert leaves the column at its default."""
    results, _ = parse_run_results(_line({"host": "web", "facts": {}, "stats": STATS}))

    assert "changed_tasks" not in results["web"]
