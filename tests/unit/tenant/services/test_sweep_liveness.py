"""A sweep's last-success gauge is what its staleness alert watches, so it
must not move when the sweep did nothing useful."""

import pytest
from psycopg.errors import UndefinedColumn, UndefinedTable
from sqlalchemy.exc import ProgrammingError

from tenant.services import run_reconciler as rr
from tenant.services import schedule_sweep

pytestmark = pytest.mark.unit


def test_a_failed_namespace_discovery_is_not_an_empty_fleet(mocker):
    mocker.patch.object(rr.DatabaseManager, "database_exists", return_value=True)
    mocker.patch.object(rr, "session_scope", side_effect=RuntimeError("root db down"))

    with pytest.raises(RuntimeError):
        rr._discover_tenant_namespaces()


def _one_tick(mocker, failing: set[str]):
    mocker.patch.object(rr, "_discover_tenant_namespaces", return_value=["a", "b"])
    mocker.patch.object(schedule_sweep, "claim_each", lambda _db, items, _key: iter(items))
    mocker.patch.object(schedule_sweep._stop_event, "is_set", return_value=False)
    mocker.patch.object(schedule_sweep._stop_event, "wait", return_value=True)

    def _fire(namespace, _now, _key):
        if namespace in failing:
            raise RuntimeError("tenant db down")
        return 0

    mocker.patch.object(schedule_sweep, "fire_due_schedules", _fire)
    mocker.patch.object(schedule_sweep, "fire_due_inventory_syncs", return_value=0)
    mocker.patch.object(schedule_sweep, "advance_active_workflows", return_value=0)
    return mocker.patch.object(schedule_sweep, "_record_sweep_completed")


def test_schedule_sweep_is_not_recorded_when_every_namespace_failed(mocker):
    recorded = _one_tick(mocker, failing={"a", "b"})

    schedule_sweep._sweep_loop()

    recorded.assert_not_called()


def test_schedule_sweep_is_recorded_when_some_namespaces_succeed(mocker):
    recorded = _one_tick(mocker, failing={"a"})

    schedule_sweep._sweep_loop()

    recorded.assert_called_once()


def test_an_empty_root_database_is_first_boot_not_an_error(mocker):
    """Compose creates the root database empty and starts the tenant before root migrates it."""
    mocker.patch.object(rr.DatabaseManager, "database_exists", return_value=True)
    missing = ProgrammingError("SELECT", {}, UndefinedTable("no namespaces"))
    mocker.patch.object(rr, "session_scope", side_effect=missing)
    assert rr._discover_tenant_namespaces() == []


def test_any_other_sql_error_still_propagates(mocker):
    mocker.patch.object(rr.DatabaseManager, "database_exists", return_value=True)
    broken = ProgrammingError("SELECT", {}, UndefinedColumn("no data_key"))
    mocker.patch.object(rr, "session_scope", side_effect=broken)
    with pytest.raises(ProgrammingError):
        rr._discover_tenant_namespaces()
