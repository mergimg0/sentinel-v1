"""Tests for the Lane Event State Machine."""

import pytest
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from lane_state_machine import (
    LaneState, FailureClass, WorkerLane, LaneRegistry,
    is_valid_transition, is_terminal, RECOVERY_RECIPES,
)


def test_valid_transitions():
    assert is_valid_transition(LaneState.SPAWNING, LaneState.READY_FOR_PROMPT)
    assert is_valid_transition(LaneState.RUNNING, LaneState.FINISHED)
    assert is_valid_transition(LaneState.FINISHED, LaneState.GRADUATED)


def test_invalid_transitions():
    assert not is_valid_transition(LaneState.SPAWNING, LaneState.GRADUATED)
    assert not is_valid_transition(LaneState.RUNNING, LaneState.MERGED)
    assert not is_valid_transition(LaneState.RECONCILED, LaneState.RUNNING)


def test_terminal_states():
    assert is_terminal(LaneState.RECONCILED)
    assert is_terminal(LaneState.SUPERSEDED)
    assert is_terminal(LaneState.FAILED)
    assert not is_terminal(LaneState.RUNNING)
    assert not is_terminal(LaneState.SPAWNING)


def test_worker_lane_transitions():
    lane = WorkerLane("w1", spec_id="s1")
    assert lane.state == LaneState.SPAWNING

    lane.transition(LaneState.READY_FOR_PROMPT)
    assert lane.state == LaneState.READY_FOR_PROMPT

    lane.transition(LaneState.RUNNING)
    assert lane.state == LaneState.RUNNING

    lane.transition(LaneState.FINISHED)
    assert lane.state == LaneState.FINISHED

    lane.transition(LaneState.GRADUATED)
    assert lane.state == LaneState.GRADUATED


def test_invalid_transition_raises():
    lane = WorkerLane("w1")
    with pytest.raises(ValueError, match="Invalid transition"):
        lane.transition(LaneState.GRADUATED)


def test_fail_convenience():
    lane = WorkerLane("w1")
    lane.transition(LaneState.READY_FOR_PROMPT)
    lane.transition(LaneState.RUNNING)
    event = lane.fail(FailureClass.TIMEOUT)
    assert lane.state == LaneState.FAILED
    assert lane.failure_class == FailureClass.TIMEOUT
    assert event.failure_class == FailureClass.TIMEOUT


def test_recovery_recipe():
    lane = WorkerLane("w1")
    lane.transition(LaneState.READY_FOR_PROMPT)
    lane.transition(LaneState.RUNNING)
    lane.fail(FailureClass.TIMEOUT)
    recovery = lane.get_recovery()
    assert recovery is not None
    assert recovery["action"] == "recover"
    assert recovery["recipe"] == "kill_and_retry"


def test_recovery_escalation():
    lane = WorkerLane("w1")
    lane.transition(LaneState.READY_FOR_PROMPT)
    lane.transition(LaneState.RUNNING)
    lane.fail(FailureClass.TIMEOUT)
    lane.get_recovery()  # Attempt 1 (max is 1)
    recovery = lane.get_recovery()
    assert recovery["action"] == "escalate"


def test_events_logged():
    lane = WorkerLane("w1")
    lane.transition(LaneState.READY_FOR_PROMPT)
    lane.transition(LaneState.RUNNING)
    assert len(lane.events) == 2
    assert lane.events[0].to_state == LaneState.READY_FOR_PROMPT
    assert lane.events[1].to_state == LaneState.RUNNING


def test_to_dict():
    lane = WorkerLane("w1", spec_id="s1", branch="feat/x")
    lane.transition(LaneState.READY_FOR_PROMPT)
    d = lane.to_dict()
    assert d["worker_id"] == "w1"
    assert d["state"] == "ready_for_prompt"
    assert d["spec_id"] == "s1"


def test_lane_registry_create(tmp_path):
    registry = LaneRegistry(tmp_path)
    lane = registry.create("w1", spec_id="s1")
    assert lane.state == LaneState.SPAWNING
    assert registry.count_active() == 1


def test_lane_registry_transition(tmp_path):
    registry = LaneRegistry(tmp_path)
    registry.create("w1")
    event = registry.transition("w1", LaneState.READY_FOR_PROMPT)
    assert event is not None
    assert event.to_state == LaneState.READY_FOR_PROMPT


def test_lane_registry_persistence(tmp_path):
    reg1 = LaneRegistry(tmp_path)
    reg1.create("w1")
    reg1.transition("w1", LaneState.READY_FOR_PROMPT)

    reg2 = LaneRegistry(tmp_path)
    lane = reg2.get("w1")
    assert lane is not None
    assert lane.state == LaneState.READY_FOR_PROMPT


def test_lane_registry_cleanup(tmp_path):
    registry = LaneRegistry(tmp_path)
    registry.create("w1")
    registry.transition("w1", LaneState.READY_FOR_PROMPT)
    registry.transition("w1", LaneState.RUNNING)
    registry.transition("w1", LaneState.FAILED, failure_class=FailureClass.TIMEOUT)
    removed = registry.cleanup_terminal()
    assert removed == 1
    assert registry.count_active() == 0


def test_all_failure_classes_have_recipes():
    for fc in FailureClass:
        assert fc in RECOVERY_RECIPES, f"No recovery recipe for {fc}"
