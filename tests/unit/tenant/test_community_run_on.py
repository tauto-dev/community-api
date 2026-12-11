"""Execution target in community: no customer runners, auto = default cluster."""

import pytest
from fastapi import HTTPException

from tenant.services import runner_scheduling as sched
from tenant.services.runner_types import RunTarget

pytestmark = pytest.mark.unit


def test_auto_targets_default_cluster_in_community(community, mocker):
    # a stale enabled runner row must not be consulted
    enabled = mocker.patch.object(sched, "enabled_runners", return_value=[object()])
    reserve = mocker.patch.object(sched, "reserve_runner")

    assert sched.schedule_target("ns", "auto") == RunTarget("tauto")
    enabled.assert_not_called()
    reserve.assert_not_called()


def test_stored_customer_play_refuses_the_run_in_community(community):
    with pytest.raises(HTTPException) as exc:
        sched.schedule_target("ns", "customer", 3)
    assert exc.value.status_code == 422
    assert exc.value.detail == "external_runners_unavailable"


@pytest.mark.cloud_only
def test_cloud_auto_still_picks_runner(mocker):
    eu = mocker.Mock(id=2)
    eu.name = "eu"
    mocker.patch.object(sched, "enabled_runners", return_value=[eu])
    mocker.patch.object(sched, "reserve_runner", return_value=eu)

    assert sched.schedule_target("ns", "auto", None, "j") == RunTarget("customer", 2, "eu")


def test_rejected_run_on_leaves_the_play_untouched(community):
    from tenant.models.Play import Play
    from tenant.schemas.plays import PlayForm
    from tenant.services.play_service import _apply_settings

    play = Play(name="deploy", description="before")
    with pytest.raises(HTTPException):
        _apply_settings(play, PlayForm(description="after", run_on="customer"))
    assert play.description == "before"
