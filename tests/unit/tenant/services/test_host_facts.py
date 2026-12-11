import base64
import json
from datetime import date

import pytest

from tenant.services.host_facts import (
    derive_fact_columns,
    parse_host_facts,
    strip_host_fact_lines,
)

pytestmark = pytest.mark.unit


def _sentinel(payload: dict) -> str:
    blob = base64.b64encode(json.dumps(payload).encode()).decode()
    return f"TAUTO_HOST_FACTS {blob}"


def test_parses_a_single_sentinel_line_out_of_log_noise():
    """The callback plugin prints one base64 line per host; the parser pulls the
    host name and fact dict back out even when the line is buried in run logs."""
    logs = "\n".join(
        [
            "PLAY [all] ******",
            "TASK [Gathering Facts] ******",
            "ok: [web1]",
            _sentinel({"host": "web1", "facts": {"distribution": "Ubuntu"}}),
            "PLAY RECAP ******",
        ]
    )

    payloads = parse_host_facts(logs)

    assert len(payloads) == 1
    assert payloads[0].host == "web1"
    assert payloads[0].facts == {"distribution": "Ubuntu"}


def test_skips_malformed_sentinel_lines():
    logs = "\n".join(
        [
            "TAUTO_HOST_FACTS not-valid-base64!!!",
            "TAUTO_HOST_FACTS " + base64.b64encode(b"not json").decode(),
            "TAUTO_HOST_FACTS " + base64.b64encode(b'["a","list"]').decode(),
            _sentinel({"facts": {"x": 1}}),  # missing host
            _sentinel({"host": "ok1", "facts": {"distribution": "Debian"}}),
        ]
    )
    payloads = parse_host_facts(logs)
    assert [p.host for p in payloads] == ["ok1"]


def test_last_occurrence_wins_per_host():
    logs = "\n".join(
        [
            _sentinel({"host": "h", "facts": {"distribution": "Ubuntu", "v": "20.04"}}),
            _sentinel({"host": "h", "facts": {"distribution": "Ubuntu", "v": "22.04"}}),
        ]
    )
    payloads = parse_host_facts(logs)
    assert len(payloads) == 1
    assert payloads[0].facts["v"] == "22.04"


def test_no_sentinel_or_empty_logs_yields_nothing():
    assert parse_host_facts("just some ansible output\n") == []
    assert parse_host_facts("") == []
    assert parse_host_facts(None) == []


def test_derive_fact_columns_maps_ansible_facts_and_flags_eol():
    facts = {
        "distribution": "Debian",
        "distribution_version": "10",
        "distribution_major_version": "10",
        "os_family": "Debian",
        "kernel": "4.19.0-21-amd64",
        "architecture": "x86_64",
        "uptime_seconds": 123456,
        "tailscale0": {"ipv4": {"address": "100.101.102.103"}},
    }
    cols = derive_fact_columns(facts, today=date(2026, 9, 3))
    assert cols["os_name"] == "Debian"
    assert cols["os_version"] == "10"
    assert cols["os_family"] == "Debian"
    assert cols["kernel"] == "4.19.0-21-amd64"
    assert cols["arch"] == "x86_64"
    assert cols["uptime_seconds"] == 123456
    assert cols["tailscale_ip"] == "100.101.102.103"
    assert cols["eol_status"] == "eol"
    assert cols["eol_date"] == date(2024, 6, 30)


def test_strip_host_fact_lines_removes_only_the_sentinel_lines():
    logs = "\n".join(
        [
            "PLAY [all] ******",
            "ok: [web1]",
            _sentinel({"host": "web1", "facts": {"distribution": "Ubuntu"}}),
            "PLAY RECAP ******",
        ]
    )
    cleaned = strip_host_fact_lines(logs)
    assert "TAUTO_HOST_FACTS" not in cleaned
    assert "PLAY [all]" in cleaned
    assert "PLAY RECAP" in cleaned
    # still parseable from the pre-strip copy
    assert parse_host_facts(logs)[0].host == "web1"
    assert parse_host_facts(cleaned) == []


def test_strip_host_fact_lines_handles_empty():
    assert strip_host_fact_lines("") == ""
    assert strip_host_fact_lines(None) == ""


def test_derive_fact_columns_tolerates_missing_facts():
    cols = derive_fact_columns({})
    assert cols["os_name"] is None
    assert cols["eol_status"] == "unknown"
    assert cols["tailscale_ip"] is None


# ── Fact history ────────────────────────────────────────────────

from tenant.services.host_facts import fact_changes, record_fact_history  # noqa: E402


def test_first_capture_is_recorded_with_no_changes():
    assert fact_changes(None, {"kernel": "6.1"}) == []


def test_identical_or_uptime_only_snapshots_record_nothing():
    before = {"kernel": "6.1", "uptime_seconds": 10}

    assert fact_changes(before, dict(before)) is None
    assert fact_changes(before, {**before, "uptime_seconds": 99999}) is None


def test_changes_list_each_key_that_moved():
    before = {"kernel": "6.1", "fqdn": "web", "pkg_mgr": "apt"}
    after = {"kernel": "6.8", "fqdn": "web", "python_version": "3.12"}

    assert fact_changes(before, after) == [
        {"key": "kernel", "before": "6.1", "after": "6.8"},
        {"key": "pkg_mgr", "before": "apt", "after": None},
        {"key": "python_version", "before": None, "after": "3.12"},
    ]


def _history(db, host="web"):
    from tenant.models.HostFactHistory import HostFactHistory

    return db.query(HostFactHistory).filter_by(host_name=host).order_by(HostFactHistory.id).all()


def _runs(db, count):
    from tenant.models.Run import Run

    runs = [Run(name=f"r-{i}") for i in range(count)]
    db.add_all(runs)
    db.flush()
    return runs


def test_history_rows_are_written_once_per_run(tenant_db):
    (run,) = _runs(tenant_db, 1)

    assert record_fact_history(tenant_db, "web", None, None, {"kernel": "6.1"}, run.id, run.name)
    # The reconciler persisting the same run again changes nothing
    record_fact_history(tenant_db, "web", None, {"kernel": "5.0"}, {"kernel": "6.1"}, run.id, "")

    rows = _history(tenant_db)
    assert [(r.run_name, r.changes) for r in rows] == [(run.name, [])]


def test_unchanged_facts_write_no_row(tenant_db):
    (run,) = _runs(tenant_db, 1)

    assert not record_fact_history(
        tenant_db, "web", None, {"kernel": "6.1"}, {"kernel": "6.1"}, run.id, run.name
    )
    assert _history(tenant_db) == []


def test_history_keeps_the_newest_rows_per_host(tenant_db, monkeypatch):
    monkeypatch.setenv("HOST_FACT_HISTORY_KEEP", "2")
    runs = _runs(tenant_db, 4)
    record_fact_history(tenant_db, "db", None, None, {"kernel": "1"}, runs[0].id, "")
    for i, run in enumerate(runs):
        record_fact_history(
            tenant_db, "web", None, {"kernel": str(i)}, {"kernel": str(i + 1)}, run.id, run.name
        )

    assert [r.run_name for r in _history(tenant_db)] == ["r-2", "r-3"]
    assert len(_history(tenant_db, "db")) == 1
