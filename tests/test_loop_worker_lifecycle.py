"""Phase 4 acceptance gate — Mission lifecycle integration.

Verifies:
  1. declare_mission auto-syncs to Red Team in-process (D4 design decision).
     If Red Team is initialized, mission.red_team_goal_id is populated.
     If Red Team rejects (vague), the mission is still saved locally and
     the response carries red_team_sync_warning (Q2 option (b)).
  2. update_mission re-syncs to Red Team via update_goal flow.
  3. POST /loop_worker/emit_checkpoint appends to checkpoints.jsonl,
     emits a loop_worker:checkpoint event into the project event_log,
     and updates mission.last_checkpoint_at.
  4. GET /loop_worker/checkpoint returns the most recent checkpoint
     or 404 when none has been emitted.
  5. checkpoints.jsonl rotation at 1000 lines (mirrors
     daemon_hooks.log_event:127-130 pattern).
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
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
    def __init__(self, state_dir: Path, project_dir: Path) -> None:
        self.state_dir = state_dir
        self.registry: dict = {}
        self.project_states: dict = {}
        self.global_state = _StubProjectState(project_dir)

    def get_or_create_project(self, p):
        return (self.global_state, p)

    def resolve_state_for_query(self, project: str):
        return self.global_state


class _CachingDaemonState(_StubDaemonState):
    def __init__(self, state_dir: Path, project_dir: Path) -> None:
        super().__init__(state_dir, project_dir)
        from state import StateManager  # noqa: E402
        self.cached_state = StateManager(state_dir=project_dir)
        self.resolve_calls: list[str] = []

    def resolve_project_by_pid(self, pid: str):
        self.resolve_calls.append(pid)
        return self.cached_state


def _build_calibration_gate():
    from red_team_calibration import load_calibrated_floors  # noqa: E402
    from red_team_emission_log import make_calibration_emission_log  # noqa: E402
    from red_team_gate import GateConfig, RedTeamGate  # noqa: E402

    floors = load_calibrated_floors()
    cfg = GateConfig(floors=floors, enable_autoresearch=False, enable_conversation_rag=False)
    return RedTeamGate(cfg=cfg, emission_log=make_calibration_emission_log(), autoresearch_loop=None)


@pytest.fixture
def lifecycle_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    project_dir = tmp_path / "projects" / "global"
    (project_dir / "loop_worker").mkdir(parents=True, exist_ok=True)
    (project_dir / "event_log.jsonl").touch()

    from daemon_loop_worker_api import register_loop_worker_routes  # noqa: E402

    app = FastAPI()
    ds = _StubDaemonState(tmp_path, project_dir)
    register_loop_worker_routes(app, ds)
    return TestClient(app), project_dir


@pytest.fixture
def lifecycle_env_with_red_team(lifecycle_env, monkeypatch):
    """Lifecycle env with a real Red Team gate + registry installed."""
    client, project_dir = lifecycle_env

    import daemon_red_team_api  # noqa: E402
    from red_team_session import SessionRegistry  # noqa: E402

    monkeypatch.setattr(daemon_red_team_api, "_gate", _build_calibration_gate())
    monkeypatch.setattr(
        daemon_red_team_api, "_registry",
        SessionRegistry(state_dir=project_dir),
    )
    # _emission_log can stay whatever it was; sync flow doesn't touch it.
    if daemon_red_team_api._emission_log is None:
        from red_team_emission_log import make_calibration_emission_log  # noqa: E402
        monkeypatch.setattr(
            daemon_red_team_api, "_emission_log", make_calibration_emission_log(),
        )
    return client, project_dir


def _declare(client: TestClient, **overrides) -> dict:
    body = {
        "project": "global",
        "objective": "Implement loop_worker lifecycle integration with Red Team sync",
        "acceptance_criteria": [
            "declare_mission populates mission.red_team_goal_id",
            "update_mission rotates goal_id and bumps version",
            "emit_checkpoint writes to checkpoints.jsonl and event_log",
        ],
        "non_goals": ["edit working session code"],
        "current_phase": "lifecycle_integration",
        "next_allowed_action": "Run the Phase 4 acceptance test",
    }
    body.update(overrides)
    resp = client.post("/loop_worker/declare_mission", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# Red Team sync (declare/update)
# ---------------------------------------------------------------------------


def test_declare_mission_syncs_to_red_team(lifecycle_env_with_red_team):
    client, _ = lifecycle_env_with_red_team
    body = _declare(client)
    assert body["red_team_goal_id"], (
        "declare_mission must populate red_team_goal_id when Red Team is initialized"
    )
    # When the goal is acceptable, no warning is surfaced.
    assert body.get("red_team_sync_warning") in (None, "")


def test_declare_mission_when_red_team_uninitialized(lifecycle_env, monkeypatch):
    """If Red Team isn't running (no _gate / _registry), the mission must
    still persist locally and the response must carry a red_team_sync_warning."""
    client, _ = lifecycle_env
    import daemon_red_team_api  # noqa: E402
    monkeypatch.setattr(daemon_red_team_api, "_gate", None)
    monkeypatch.setattr(daemon_red_team_api, "_registry", None)
    body = _declare(client)
    assert body["red_team_goal_id"] is None
    assert body.get("red_team_sync_warning")
    assert "red_team" in body["red_team_sync_warning"].lower()


def test_update_mission_re_syncs_to_red_team(lifecycle_env_with_red_team):
    client, _ = lifecycle_env_with_red_team
    initial = _declare(client)
    initial_goal_id = initial["red_team_goal_id"]
    assert initial_goal_id

    resp = client.post("/loop_worker/update_mission", json={
        "project": "global",
        "objective": "Implement loop_worker lifecycle with checkpoint rotation and tests",
        "current_phase": "checkpoint_rotation",
    })
    assert resp.status_code == 200, resp.text
    updated = resp.json()
    assert updated["mission_version"] == 2
    # Free-form update rotates goal_id (matches /red_team/update_goal contract).
    assert updated["red_team_goal_id"]
    assert updated["red_team_goal_id"] != initial_goal_id


# ---------------------------------------------------------------------------
# Checkpoint emission
# ---------------------------------------------------------------------------


def _emit_cp(client: TestClient, **overrides):  # returns httpx Response
    body = {
        "project_id": "global",
        "mission_version": 1,
        "objective": "Implement loop_worker lifecycle integration with Red Team sync",
        "phase": "lifecycle_integration",
        "verified_progress": [
            {"item": "declare_mission auto-syncs", "evidence": [{"event_id": "evt-1", "quote": "..."}]}
        ],
        "unverified_claims": [],
        "drift_risk": "low",
        "drift_alerts": [],
        "next_action": "Run Phase 4 gate",
        "stop_condition": "All Phase 4 tests pass",
        "emitted_at": datetime.now(timezone.utc).isoformat(),
    }
    body.update(overrides)
    resp = client.post("/loop_worker/emit_checkpoint", json=body)
    return resp


def test_emit_checkpoint_writes_to_jsonl_and_event_log(lifecycle_env):
    client, project_dir = lifecycle_env
    _declare(client)
    resp = _emit_cp(client)
    assert resp.status_code == 200, resp.text

    cp_path = project_dir / "loop_worker" / "checkpoints.jsonl"
    assert cp_path.exists()
    lines = [line for line in cp_path.read_text().splitlines() if line]
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["phase"] == "lifecycle_integration"

    # Event log carries a loop_worker:checkpoint entry so other modes can see it.
    # daemon_hooks.log_event writes flat {"ts", "type", ...spread} per the
    # production convention (see daemon_hooks.py:117-121).
    event_log = project_dir / "event_log.jsonl"
    events = [json.loads(line) for line in event_log.read_text().splitlines() if line]
    assert any(e.get("type") == "loop_worker:checkpoint" for e in events), (
        f"event_log must contain a loop_worker:checkpoint record; got {[e.get('type') for e in events]}"
    )


def test_emit_checkpoint_surfaces_route_event_failure_as_500(lifecycle_env, monkeypatch):
    """Hardening: per-mode fan-out failure must NOT silently 200.
    /consume/<other_mode> visibility is load-bearing for I5; a fail-soft
    warning would let the API claim success while the spec invariant is
    broken. Caller treats 500 as 'manual inspection needed', not 'retry'."""
    client, project_dir = lifecycle_env
    _declare(client)

    import state as state_mod  # noqa: E402

    def _boom(self, event):
        raise RuntimeError("synthetic route_event failure for hardening test")

    monkeypatch.setattr(state_mod.StateManager, "route_event", _boom)
    resp = _emit_cp(client, phase="must_500_on_route_failure")
    assert resp.status_code == 500, resp.text
    assert "routing failed" in resp.text or "fanout" in resp.text.lower() or "route" in resp.text.lower()

    # No loop_worker:checkpoint should reach any per-mode queue (route_event raised).
    for mode in ("arch_sentinel", "red_team"):
        per_mode = project_dir / "modes" / mode / "events.jsonl"
        if per_mode.exists():
            rows = [json.loads(line) for line in per_mode.read_text().splitlines() if line]
            assert not any(
                r.get("event_type") == "loop_worker:checkpoint"
                and r.get("payload", {}).get("phase") == "must_500_on_route_failure"
                for r in rows
            ), f"route_event was patched to raise; mode {mode!r} should not have received the event"


def test_emit_checkpoint_routes_to_other_modes_consume_queues(lifecycle_env):
    """Per review P1.1: /consume/<mode> reads modes/<mode>/events.jsonl, NOT
    event_log.jsonl. The checkpoint must therefore land in every per-mode
    events.jsonl (state.route_event fans out to config.ALL_MODES). Without
    this, other modes would never observe loop_worker:checkpoint via their
    standard consume cursor."""
    client, project_dir = lifecycle_env
    _declare(client)
    resp = _emit_cp(client, phase="route_event_smoke")
    assert resp.status_code == 200, resp.text

    # Sample two non-loop_worker modes — both must have received the event.
    for mode in ("arch_sentinel", "red_team"):
        per_mode = project_dir / "modes" / mode / "events.jsonl"
        assert per_mode.exists(), f"per-mode events.jsonl must exist for {mode}"
        rows = [json.loads(line) for line in per_mode.read_text().splitlines() if line]
        cps = [r for r in rows if r.get("event_type") == "loop_worker:checkpoint"]
        assert cps, (
            f"mode {mode!r} did not receive loop_worker:checkpoint via "
            f"state.route_event (its /consume cursor would never see this)"
        )
        assert cps[-1]["payload"]["phase"] == "route_event_smoke"


def test_emit_checkpoint_reuses_project_state_manager(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    project_dir = tmp_path / "projects" / "global"
    (project_dir / "loop_worker").mkdir(parents=True, exist_ok=True)

    from daemon_loop_worker_api import register_loop_worker_routes  # noqa: E402

    app = FastAPI()
    ds = _CachingDaemonState(tmp_path, project_dir)
    register_loop_worker_routes(app, ds)
    client = TestClient(app)
    _declare(client)
    resp = _emit_cp(client, phase="cached_state_route")
    assert resp.status_code == 200, resp.text
    assert ds.resolve_calls == ["global"]
    assert ds.cached_state.queue_depth("red_team") >= 1


def test_full_a12_cycle_fresh_state_dir(lifecycle_env):
    """Regression for the live Loop Worker cycle: per-mode event -> drift report
    -> checkpoint fan-out, all from a fresh project state directory."""
    client, project_dir = lifecycle_env
    _declare(
        client,
        acceptance_criteria=["Only edits to loop_worker_drift.py are in scope"],
        non_goals=["edit working session code"],
    )

    mode_queue = project_dir / "modes" / "loop_worker" / "events.jsonl"
    mode_queue.parent.mkdir(parents=True, exist_ok=True)
    mode_queue.write_text(json.dumps({
        "event_type": "post_tool",
        "session_id": "a12-cycle",
        "payload": {
            "tool_name": "Edit",
            "tool_input": {"file_path": "/tmp/out_of_scope.py"},
        },
    }) + "\n")

    drift = client.get("/loop_worker/drift_report?project=global")
    assert drift.status_code == 200, drift.text
    alerts = drift.json()["drift_alerts"]
    assert any(a["type"] == "SCOPE_DRIFT" for a in alerts)

    cp = _emit_cp(client, phase="a12_cycle", drift_alerts=alerts, drift_risk="high")
    assert cp.status_code == 200, cp.text
    for mode in ("arch_sentinel", "red_team", "loop_worker"):
        per_mode = project_dir / "modes" / mode / "events.jsonl"
        assert per_mode.exists()
        rows = [json.loads(line) for line in per_mode.read_text().splitlines() if line]
        assert any(
            row.get("event_type") == "loop_worker:checkpoint"
            and row.get("payload", {}).get("phase") == "a12_cycle"
            for row in rows
        )


def test_emit_checkpoint_updates_mission_last_checkpoint_at(lifecycle_env):
    client, _ = lifecycle_env
    _declare(client)
    before = client.get("/loop_worker/mission?project=global").json()
    assert before["last_checkpoint_at"] is None
    resp = _emit_cp(client)
    assert resp.status_code == 200
    after = client.get("/loop_worker/mission?project=global").json()
    assert after["last_checkpoint_at"] is not None


def test_get_checkpoint_returns_404_when_none(lifecycle_env):
    client, _ = lifecycle_env
    _declare(client)
    resp = client.get("/loop_worker/checkpoint?project=global")
    assert resp.status_code == 404


def test_get_checkpoint_returns_latest(lifecycle_env):
    client, _ = lifecycle_env
    _declare(client)
    _emit_cp(client, phase="A")
    _emit_cp(client, phase="B")
    resp = client.get("/loop_worker/checkpoint?project=global")
    assert resp.status_code == 200
    assert resp.json()["phase"] == "B"


def test_emit_checkpoint_validation_rejects_invalid_drift_risk(lifecycle_env):
    client, _ = lifecycle_env
    _declare(client)
    resp = _emit_cp(client, drift_risk="catastrophic")  # not in the literal set
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Rotation at 1000 lines (mirrors daemon_hooks.log_event:127-130)
# ---------------------------------------------------------------------------


def test_checkpoints_jsonl_rotates_at_1000_lines(lifecycle_env, monkeypatch):
    client, project_dir = lifecycle_env
    _declare(client)
    cp_path = project_dir / "loop_worker" / "checkpoints.jsonl"
    cp_path.parent.mkdir(parents=True, exist_ok=True)
    # Pre-populate with 1000 lines so the next emit triggers rotation.
    with cp_path.open("w") as f:
        for i in range(1000):
            f.write(json.dumps({"emitted_at": f"prefilled-{i}", "phase": "x"}) + "\n")

    resp = _emit_cp(client, phase="rotation_trigger")
    assert resp.status_code == 200, resp.text
    # After rotation, only the most recent records survive — exactly which
    # window is implementation-defined, but the file must NOT keep growing
    # unboundedly (assert <= 1000 lines after the next emit).
    final_lines = [line for line in cp_path.read_text().splitlines() if line]
    assert len(final_lines) <= 1000, (
        f"checkpoints.jsonl should rotate at 1000 lines; got {len(final_lines)}"
    )
    # The newly-emitted checkpoint must still be present after rotation.
    assert any('"rotation_trigger"' in line for line in final_lines), (
        "newly-emitted checkpoint must survive rotation"
    )
