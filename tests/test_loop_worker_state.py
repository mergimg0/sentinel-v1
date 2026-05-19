"""Phase 1 acceptance gate for the Loop Worker mode.

Mission contract round-trip persistence + endpoints. The Loop Worker is a
supervisory mode (no code edits ever); Phase 1 only covers the mission
contract substrate. Drift detection (Phase 3), Red Team sync (Phase 4),
and auto-consume (Phase 5) are out of scope here.

Per A0.1: loop_worker must be in config.MODES and config.MODE_DEFAULTS so
event routing and GRPO defaults are wired. test_loop_worker_in_mode_registry
guards that.
"""
from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

SENTINEL_ROOT = Path(__file__).resolve().parents[1]
if str(SENTINEL_ROOT) not in sys.path:
    sys.path.insert(0, str(SENTINEL_ROOT))

import config  # noqa: E402


class _StubProjectState:
    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir


class _StubDaemonState:
    """Minimal ds shim — _resolve_pid falls through to ('global', global_state)
    when registry is empty, matching daemon_red_team_api._resolve_pid:115-116."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.registry: dict = {}
        self.project_states: dict = {}
        self.global_state = _StubProjectState(state_dir)

    def get_or_create_project(self, p):
        return (self.global_state, p)

    def resolve_state_for_query(self, project: str):
        return self.global_state


@pytest.fixture
def loop_worker_client(tmp_path, monkeypatch):
    """Build an isolated TestClient with state_dir pointed at tmp_path.

    Phase 1 tests assume Red Team is NOT initialized (no auto-sync to
    red_team_goal_id). Earlier tests in the suite (e.g., test_red_team.py)
    may leave module-level singletons populated; we explicitly clear them
    here so Phase 1 round-trip assertions remain stable independent of
    pytest run order.
    """
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    import daemon_red_team_api  # noqa: E402
    monkeypatch.setattr(daemon_red_team_api, "_gate", None)
    monkeypatch.setattr(daemon_red_team_api, "_registry", None)

    from daemon_loop_worker_api import register_loop_worker_routes  # noqa: E402

    app = FastAPI()
    ds = _StubDaemonState(tmp_path)
    register_loop_worker_routes(app, ds)
    return TestClient(app)


# ---------------------------------------------------------------------------
# Registry / config coverage
# ---------------------------------------------------------------------------


def test_loop_worker_in_mode_registry() -> None:
    """A0.1 enforcement: routing + GRPO weight defaults must include loop_worker."""
    assert "loop_worker" in config.MODES
    assert "loop_worker" in config.ALL_MODES
    assert "loop_worker" in config.MODE_DEFAULTS
    weights = config.MODE_DEFAULTS["loop_worker"]
    assert abs(sum(weights.values()) - 1.0) < 1e-9, (
        f"loop_worker MODE_DEFAULTS weights must sum to 1.0, got {sum(weights.values())}"
    )


# ---------------------------------------------------------------------------
# Endpoint round-trip: declare → get → update
# ---------------------------------------------------------------------------


def test_declare_mission_round_trip(loop_worker_client) -> None:
    resp = loop_worker_client.post(
        "/loop_worker/declare_mission",
        json={
            "project": "global",
            "objective": "Implement loop_worker mode end to end across phases 1-5",
            "acceptance_criteria": [
                "All Phase 1-5 gates green",
                "I7 cross-mode dedup passes",
            ],
            "non_goals": ["Edit working session code"],
            "constraints": ["No Edit/Write tool calls"],
            "current_phase": "scaffold",
            "next_allowed_action": "Write Phase 1 acceptance test",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mission_version"] == 1
    assert body["objective"].startswith("Implement loop_worker")
    assert body["current_phase"] == "scaffold"
    # Red Team is forced uninitialized in the Phase 1 fixture; goal_id stays None.
    assert body["red_team_goal_id"] is None

    resp = loop_worker_client.get("/loop_worker/mission?project=global")
    assert resp.status_code == 200
    fetched = resp.json()
    assert fetched["objective"].startswith("Implement loop_worker")
    assert fetched["mission_version"] == 1


def test_update_mission_bumps_version(loop_worker_client) -> None:
    loop_worker_client.post(
        "/loop_worker/declare_mission",
        json={
            "project": "global",
            "objective": "Implement loop_worker mode end to end across phases 1-5",
            "acceptance_criteria": ["All Phase 1-5 gates green"],
            "current_phase": "scaffold",
            "next_allowed_action": "Write Phase 1 test",
        },
    )
    resp = loop_worker_client.post(
        "/loop_worker/update_mission",
        json={
            "project": "global",
            "current_phase": "drift_detection",
            "next_allowed_action": "Implement D1-D5 detectors",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mission_version"] == 2
    assert body["current_phase"] == "drift_detection"
    assert body["next_allowed_action"] == "Implement D1-D5 detectors"
    # Untouched fields preserved
    assert body["objective"].startswith("Implement loop_worker")


def test_update_rejects_when_no_mission_declared(loop_worker_client) -> None:
    resp = loop_worker_client.post(
        "/loop_worker/update_mission",
        json={"project": "global", "current_phase": "x"},
    )
    assert resp.status_code == 404


def test_update_cannot_override_auto_managed_fields(loop_worker_client) -> None:
    loop_worker_client.post(
        "/loop_worker/declare_mission",
        json={
            "project": "global",
            "objective": "Implement loop_worker mode end to end across phases 1-5",
            "acceptance_criteria": ["All Phase 1-5 gates green"],
            "current_phase": "scaffold",
            "next_allowed_action": "Write Phase 1 test",
        },
    )
    # mission_version, red_team_goal_id, declared_at are auto-managed
    resp = loop_worker_client.post(
        "/loop_worker/update_mission",
        json={
            "project": "global",
            "mission_version": 999,
            "red_team_goal_id": "cheat",
            "current_phase": "tampering_attempt",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["mission_version"] == 2  # auto-bumped, not 999
    assert body["red_team_goal_id"] is None  # not overridable
    assert body["current_phase"] == "tampering_attempt"  # legitimate field still applied


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def test_objective_too_short_rejected(loop_worker_client) -> None:
    """Spec §6 Phase 1: objective must be ≥ 20 chars."""
    resp = loop_worker_client.post(
        "/loop_worker/declare_mission",
        json={
            "project": "global",
            "objective": "x",
            "acceptance_criteria": ["Some criterion long enough"],
            "current_phase": "scaffold",
            "next_allowed_action": "...",
        },
    )
    assert resp.status_code == 422


def test_objective_low_token_count_rejected(loop_worker_client) -> None:
    """Spec §6 Phase 1: objective must contain ≥ 5 alphabetic tokens (length ≥ 2)."""
    resp = loop_worker_client.post(
        "/loop_worker/declare_mission",
        json={
            "project": "global",
            "objective": "aaaaaaaaaaaaaaaaaaaaaaaaaa",  # 26 chars, 1 token
            "acceptance_criteria": ["Some criterion long enough"],
            "current_phase": "scaffold",
            "next_allowed_action": "...",
        },
    )
    assert resp.status_code == 422


def test_acceptance_criteria_empty_rejected(loop_worker_client) -> None:
    """Spec §6 Phase 1: acceptance_criteria must have ≥ 1 entry."""
    resp = loop_worker_client.post(
        "/loop_worker/declare_mission",
        json={
            "project": "global",
            "objective": "Implement loop_worker mode end to end across phases 1-5",
            "acceptance_criteria": [],
            "current_phase": "scaffold",
            "next_allowed_action": "...",
        },
    )
    assert resp.status_code == 422


def test_acceptance_criterion_too_short_rejected(loop_worker_client) -> None:
    """Spec §6 Phase 1: each acceptance criterion must be ≥ 10 chars."""
    resp = loop_worker_client.post(
        "/loop_worker/declare_mission",
        json={
            "project": "global",
            "objective": "Implement loop_worker mode end to end across phases 1-5",
            "acceptance_criteria": ["short"],
            "current_phase": "scaffold",
            "next_allowed_action": "...",
        },
    )
    assert resp.status_code == 422


def test_next_allowed_action_required(loop_worker_client) -> None:
    resp = loop_worker_client.post(
        "/loop_worker/declare_mission",
        json={
            "project": "global",
            "objective": "Implement loop_worker mode end to end across phases 1-5",
            "acceptance_criteria": ["All Phase 1-5 gates green"],
            "current_phase": "scaffold",
            "next_allowed_action": "",
        },
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# 404 path
# ---------------------------------------------------------------------------


def test_get_mission_returns_404_when_undeclared(loop_worker_client) -> None:
    resp = loop_worker_client.get("/loop_worker/mission?project=global")
    assert resp.status_code == 404


@pytest.mark.parametrize("project", ["../../tmp/x", "/tmp/x"])
def test_loop_worker_project_rejects_path_traversal(loop_worker_client, project) -> None:
    resp = loop_worker_client.get(f"/loop_worker/mission?project={project}")
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Persistence directly through the loop_worker_state helpers
# ---------------------------------------------------------------------------


def test_save_load_round_trip(tmp_path, monkeypatch) -> None:
    """Phase-1 helpers must round-trip a contract through the filesystem."""
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    from loop_worker_state import (  # noqa: E402
        MissionContract,
        load_mission,
        save_mission,
    )

    contract = MissionContract(
        project_id="testproj-abc123",
        objective="Implement loop_worker mode end to end across phases 1-5",
        acceptance_criteria=["All Phase 1-5 gates green"],
        non_goals=["Edit working session code"],
        constraints=["No Edit/Write tool calls"],
        current_phase="scaffold",
        next_allowed_action="Write Phase 1 acceptance test",
        declared_at="2026-05-05T00:00:00+00:00",
        last_updated_at="2026-05-05T00:00:00+00:00",
    )
    save_mission("testproj-abc123", contract)
    loaded = load_mission("testproj-abc123")
    assert loaded is not None
    assert loaded.objective == contract.objective
    assert loaded.mission_version == 1
    assert loaded.acceptance_criteria == contract.acceptance_criteria


def test_load_returns_none_when_file_missing(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    from loop_worker_state import load_mission  # noqa: E402

    assert load_mission("never-declared-xyz") is None


def test_update_mission_serializes_concurrent_version_bumps(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    from loop_worker_state import (  # noqa: E402
        MissionContract,
        load_mission,
        save_mission,
        update_mission,
    )

    contract = MissionContract(
        project_id="race_proj",
        objective="Implement loop_worker mission state concurrency control safely",
        acceptance_criteria=["Every concurrent update bumps mission_version once"],
        current_phase="initial",
        next_allowed_action="Run concurrent update regression test",
        declared_at="2026-05-05T00:00:00+00:00",
        last_updated_at="2026-05-05T00:00:00+00:00",
    )
    save_mission("race_proj", contract)

    def _update(i: int) -> int:
        updated = update_mission("race_proj", {"current_phase": f"phase-{i}"})
        assert updated is not None
        return updated.mission_version

    with ThreadPoolExecutor(max_workers=8) as pool:
        versions = sorted(pool.map(_update, range(20)))

    assert versions == list(range(2, 22))
    final = load_mission("race_proj")
    assert final is not None
    assert final.mission_version == 21
