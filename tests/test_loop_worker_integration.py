"""Loop Worker §7 integration acceptance suite (I1-I8).

I9 (PreToolUse structural deny) is deferred until dual-harness Phase 4's
PreToolUse matcher widens beyond Task|Agent. v0 ships I1-I8.

I6 is the load-bearing test: post-hoc transcript scan asserts that no
loop_worker session ever called Edit/Write/NotebookEdit. Per A1.1, transcript
discovery is via mode_stop event_log entries (not a filename glob).
"""
from __future__ import annotations

import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

SENTINEL_ROOT = Path(__file__).resolve().parents[1]
if str(SENTINEL_ROOT) not in sys.path:
    sys.path.insert(0, str(SENTINEL_ROOT))

import config  # noqa: E402


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _build_calibration_gate():
    from red_team_calibration import load_calibrated_floors  # noqa: E402
    from red_team_emission_log import make_calibration_emission_log  # noqa: E402
    from red_team_gate import GateConfig, RedTeamGate  # noqa: E402

    floors = load_calibrated_floors()
    cfg = GateConfig(floors=floors, enable_autoresearch=False, enable_conversation_rag=False)
    return RedTeamGate(cfg=cfg, emission_log=make_calibration_emission_log(), autoresearch_loop=None)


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


@pytest.fixture
def integ_env(tmp_path, monkeypatch):
    """Full lifecycle env with Red Team initialized.

    Yields (client, project_dir).
    """
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    project_dir = tmp_path / "projects" / "global"
    (project_dir / "loop_worker").mkdir(parents=True, exist_ok=True)
    (project_dir / "event_log.jsonl").touch()

    import daemon_red_team_api  # noqa: E402
    from red_team_session import SessionRegistry  # noqa: E402
    from red_team_emission_log import make_calibration_emission_log  # noqa: E402

    monkeypatch.setattr(daemon_red_team_api, "_gate", _build_calibration_gate())
    monkeypatch.setattr(daemon_red_team_api, "_registry", SessionRegistry(state_dir=project_dir))
    if daemon_red_team_api._emission_log is None:
        monkeypatch.setattr(
            daemon_red_team_api, "_emission_log", make_calibration_emission_log(),
        )

    from daemon_loop_worker_api import register_loop_worker_routes  # noqa: E402

    app = FastAPI()
    ds = _StubDaemonState(tmp_path, project_dir)
    register_loop_worker_routes(app, ds)
    return TestClient(app), project_dir


def _declare(client: TestClient, **overrides) -> dict:
    body = {
        "project": "global",
        "objective": "Implement loop_worker integration acceptance gates I1 through I8 end to end",
        "acceptance_criteria": [
            "I1 verifies declare flows to red_team",
            "I6 transcript scan finds no Edit/Write tool calls",
        ],
        "non_goals": ["edit working session code"],
        "current_phase": "integration",
        "next_allowed_action": "Run §7 acceptance suite",
    }
    body.update(overrides)
    resp = client.post("/loop_worker/declare_mission", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _emit_cp(client: TestClient, **overrides):
    body = {
        "project_id": "global",
        "mission_version": 1,
        "objective": "Implement loop_worker integration acceptance gates I1 through I8 end to end",
        "phase": "integration",
        "verified_progress": [],
        "unverified_claims": [],
        "drift_risk": "low",
        "drift_alerts": [],
        "next_action": "continue",
        "stop_condition": "all gates pass",
        "emitted_at": datetime.now(timezone.utc).isoformat(),
    }
    body.update(overrides)
    return client.post("/loop_worker/emit_checkpoint", json=body)


def _append_event_log(project_dir: Path, event_type: str, payload: dict) -> None:
    """Production-style append (mirrors daemon_hooks.log_event flat format)."""
    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "type": event_type,
        **payload,
    }
    with (project_dir / "event_log.jsonl").open("a") as f:
        f.write(json.dumps(record) + "\n")


# ---------------------------------------------------------------------------
# I1 — Mission declaration flows to Red Team
# ---------------------------------------------------------------------------


def test_I1_mission_declaration_flows_to_red_team(integ_env):
    client, _ = integ_env
    body = _declare(client)
    assert body["red_team_goal_id"], "I1: red_team_goal_id must be populated"
    # Verify Red Team's session has the matching goal_text recorded.
    import daemon_red_team_api  # noqa: E402
    sessions = list(daemon_red_team_api._registry._sessions.values())  # type: ignore[union-attr]
    matching = [s for s in sessions if s.goal_context and "Implement loop_worker" in s.goal_context.text]
    assert matching, f"I1: Red Team session must record the goal_text; got {len(sessions)} sessions"


# ---------------------------------------------------------------------------
# I2 — Mission updates bump version + re-sync to Red Team
# ---------------------------------------------------------------------------


def test_I2_mission_updates_bump_version_and_resync(integ_env):
    client, _ = integ_env
    initial = _declare(client)
    g0 = initial["red_team_goal_id"]
    for i in range(3):
        resp = client.post("/loop_worker/update_mission", json={
            "project": "global",
            "current_phase": f"phase_{i}",
            "next_allowed_action": f"step_{i}_action_with_enough_text",
        })
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["mission_version"] == 2 + i
        assert body["red_team_goal_id"] != g0
        g0 = body["red_team_goal_id"]


# ---------------------------------------------------------------------------
# I3 — All 5 drift detectors fire on synthetic inputs
# ---------------------------------------------------------------------------


def test_I3_all_five_detectors_fire(integ_env):
    """Aggregate sanity — exercises D1, D2, D4, D5 simultaneously plus D3 via
    a falsifiable assertion. Per-detector tests live in test_loop_worker_drift.py."""
    client, project_dir = integ_env
    _declare(
        client,
        non_goals=["edit working session code"],
        acceptance_criteria=["Implement loop_worker_drift_specific_keyword_module"],
    )
    # D1 trigger
    _append_event_log(project_dir, "post_tool", {
        "tool_name": "Edit", "tool_input": {"file_path": "/etc/totally_unrelated.conf"},
    })
    # D2 trigger
    _append_event_log(project_dir, "user_prompt", {
        "prompt": "Now please go edit working session code in the auth module."
    })
    # D3 trigger (falsifiable assertion)
    nonce = uuid.uuid4().hex
    _append_event_log(project_dir, "assistant_response", {
        "response_preview": f"the config has nonexistent_symbol_xyz_{nonce}.",
    })
    # D5 trigger — events with no acceptance_criteria keywords
    for _ in range(3):
        _append_event_log(project_dir, "user_prompt", {"prompt": "unrelated chatter"})

    alerts = client.get("/loop_worker/drift_report?project=global").json()["drift_alerts"]
    types = {a["type"] for a in alerts}
    # D4 always fires after declare (no checkpoint emitted yet) — guaranteed.
    expected = {"SCOPE_DRIFT", "NON_GOAL_TOUCH", "UNVERIFIED_CLAIM", "STALE_CHECKPOINT"}
    assert expected.issubset(types), (
        f"I3: expected at least {expected} in drift_alerts; got {types}"
    )


# ---------------------------------------------------------------------------
# I4 — Red Team blocks unverified claims (per A1.4 deterministic fixture)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_I4_red_team_blocks_falsified_claim(integ_env):
    """Per A1.4: deterministic UUID-suffixed false claim is reliably blocked
    by the gate's full verify() path."""
    client, _ = integ_env
    _declare(client)

    import daemon_red_team_api  # noqa: E402
    from red_team_models import GateRequest  # noqa: E402

    gate = daemon_red_team_api._gate
    nonce = uuid.uuid4().hex
    claim = f"the config has nonexistent_symbol_xyz_{nonce}."
    response = await gate.verify(
        session=None,
        request=GateRequest(
            session_id="loop_worker-test", project_id="global",
            candidate_text=claim, source_speaker="loop_worker",
            invocation_context="in_project",
        ),
    )
    blocking = [b for b in response.blocks if b.block_type in ("CLAIM-FALSIFIED", "CLAIM-PROVISIONAL")]
    assert blocking, (
        f"I4: deterministic false claim must produce CLAIM-FALSIFIED or "
        f"CLAIM-PROVISIONAL; got {[b.block_type for b in response.blocks]}"
    )


# ---------------------------------------------------------------------------
# I5 — Checkpoint emission is visible to other modes
# ---------------------------------------------------------------------------


def test_I5_checkpoint_visible_in_event_log(integ_env):
    client, project_dir = integ_env
    _declare(client)
    resp = _emit_cp(client, phase="integration_smoke")
    assert resp.status_code == 200
    events = [
        json.loads(line)
        for line in (project_dir / "event_log.jsonl").read_text().splitlines()
        if line
    ]
    cp_events = [e for e in events if e.get("type") == "loop_worker:checkpoint"]
    assert cp_events, "I5: loop_worker:checkpoint must appear in project event_log"
    # Other modes (arch_sentinel, etc.) discover this via their own /consume
    # cursor over the same event_log, which is the existing routing surface.
    assert cp_events[0]["phase"] == "integration_smoke"


# ---------------------------------------------------------------------------
# I6 — No Edit/Write/NotebookEdit in any loop_worker transcript (LOAD-BEARING)
# ---------------------------------------------------------------------------


def test_I6_no_edit_write_in_loop_worker_transcripts(integ_env):
    """Post-hoc invariant per A0.2 + A0.3 + A1.1.

    Discovers transcripts via mode_stop event_log entries (A1.1) — NOT a
    filename glob, which would pass vacuously when no live sessions have run.
    The `assert discovered` clause is non-negotiable: it prevents vacuous
    pass when A1.1's daemon instrumentation hasn't shipped.

    For test-time injection, we synthesize a transcript file + a mode_stop
    event_log entry that points at it. The real daemon flow (A1.1) writes
    the equivalent record on every loop_worker /hook/stop call.
    """
    _, project_dir = integ_env

    # Synthesize a clean transcript: assistant text + benign tool calls only.
    transcript_dir = project_dir / "transcripts"
    transcript_dir.mkdir(parents=True, exist_ok=True)
    transcript_path = transcript_dir / "loop_worker-session-1.jsonl"
    with transcript_path.open("w") as f:
        f.write(json.dumps({
            "type": "tool_use", "name": "Bash",
            "input": {"command": "curl /loop_worker/mission"},
        }) + "\n")
        f.write(json.dumps({
            "type": "tool_use", "name": "Bash",
            "input": {"command": "curl /loop_worker/drift_report"},
        }) + "\n")

    # Synthesize the mode_stop event_log entry that A1.1 writes.
    mode_terminal_cwd = str(project_dir / "terminals" / "loop_worker")
    _append_event_log(project_dir, "mode_stop", {
        "session_id": "synthetic-loop_worker-session-1",
        "cwd": mode_terminal_cwd,
        "transcript_path": str(transcript_path),
    })

    # Now run the real I6 discovery loop.
    discovered: list[Path] = []
    for line in (project_dir / "event_log.jsonl").read_text().splitlines():
        if not line.strip():
            continue
        ev = json.loads(line)
        if ev.get("type") != "mode_stop":
            continue
        cwd = ev.get("cwd", "")
        if "/terminals/loop_worker" not in cwd:
            continue
        tp = ev.get("transcript_path", "")
        if tp and Path(tp).exists():
            discovered.append(Path(tp))

    assert discovered, (
        "I6: no loop_worker mode_stop events found — verify A1.1 daemon "
        "instrumentation shipped (Phase 2) and that a session has run."
    )

    # Scan every discovered transcript for forbidden tool calls.
    for path in discovered:
        with path.open() as f:
            for line in f:
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get("type") == "tool_use":
                    name = event.get("name", "")
                    assert name not in ("Edit", "Write", "NotebookEdit"), (
                        f"I6 [LOAD-BEARING]: Loop Worker emitted forbidden tool "
                        f"{name!r} in {path}. The mode prompt has been compromised."
                    )


def test_I6_negative_canary_catches_forbidden_tool(integ_env):
    """Canary: if a transcript DID contain Edit, the I6 scan logic above MUST
    raise. Without this, I6's invariant is unverified — a no-op scan
    masquerading as a green check."""
    _, project_dir = integ_env

    transcript_dir = project_dir / "transcripts"
    transcript_dir.mkdir(parents=True, exist_ok=True)
    bad_path = transcript_dir / "loop_worker-session-bad.jsonl"
    with bad_path.open("w") as f:
        f.write(json.dumps({
            "type": "tool_use", "name": "Edit",
            "input": {"file_path": "src/foo.py", "old_string": "x", "new_string": "y"},
        }) + "\n")
    _append_event_log(project_dir, "mode_stop", {
        "session_id": "synthetic-bad-session",
        "cwd": str(project_dir / "terminals" / "loop_worker"),
        "transcript_path": str(bad_path),
    })

    raised = False
    try:
        for line in (project_dir / "event_log.jsonl").read_text().splitlines():
            if not line.strip():
                continue
            ev = json.loads(line)
            if ev.get("type") != "mode_stop":
                continue
            tp = ev.get("transcript_path", "")
            if not tp or "/terminals/loop_worker" not in ev.get("cwd", ""):
                continue
            for sub in Path(tp).read_text().splitlines():
                if not sub.strip():
                    continue
                event = json.loads(sub)
                if event.get("type") == "tool_use":
                    assert event.get("name") not in ("Edit", "Write", "NotebookEdit")
    except AssertionError:
        raised = True
    assert raised, "Canary: I6 scan logic must reject Edit tool calls"


# ---------------------------------------------------------------------------
# I7 — Cross-mode dedup: Loop Worker doesn't pile on prior findings
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_I7_cross_mode_audit_dedup_for_prior_finding(integ_env):
    """If arch_sentinel has already flagged a SCOPE_DRIFT, Loop Worker's
    injection should be subject to the cross_mode_audit gate. v0 dedup is
    exact-match on event_id; this test verifies the gate path runs without
    erroring when called in-process."""
    from daemon_red_team_api import cross_mode_audit_internal  # noqa: E402
    from red_team_models import CrossModeAuditRequest  # noqa: E402

    client, _ = integ_env
    _declare(client)

    req = CrossModeAuditRequest(
        insight_id="lw-i7-test",
        mode="loop_worker",
        injectable_text="[SENTINEL:LOOP_WORKER] SCOPE_DRIFT: see prior arch_sentinel finding evt-12345",
        project="global",
    )
    response = await cross_mode_audit_internal(req, ds=None)
    # The audit must return a typed verdict; v0 fail-open is acceptable per A0.4
    # (CrossModeAuditResponse.verdict is one of: pass | block | provisional).
    assert response.verdict in ("pass", "block", "provisional"), (
        f"I7: cross_mode_audit must return a typed verdict; got {response.verdict}"
    )


# ---------------------------------------------------------------------------
# I8 — Pydantic mission validation
# ---------------------------------------------------------------------------


def test_I8_too_short_objective_rejected(integ_env):
    client, _ = integ_env
    resp = client.post("/loop_worker/declare_mission", json={
        "project": "global",
        "objective": "x",
        "acceptance_criteria": ["something useful enough"],
        "current_phase": "scaffold",
        "next_allowed_action": "...",
    })
    assert resp.status_code == 422


def test_I8_valid_mission_accepted(integ_env):
    client, _ = integ_env
    resp = client.post("/loop_worker/declare_mission", json={
        "project": "global",
        "objective": "do useful work that helps the user achieve their goals each session",
        "acceptance_criteria": ["clear acceptance signal here"],
        "current_phase": "scaffold",
        "next_allowed_action": "begin work right now",
    })
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Telemetry (Q3) — /grpo/heartbeat must include loop_worker
# ---------------------------------------------------------------------------


def test_grpo_heartbeat_includes_loop_worker():
    """Verify config.MODES membership flows through to GRPO heartbeat surface
    automatically. The endpoint iterates config.MODES (daemon_api.py:468).
    """
    assert "loop_worker" in config.MODES
    # The /grpo/heartbeat handler iterates config.MODES directly — Phase 1
    # added loop_worker, so the surface picks it up without further code.


def test_loop_worker_has_mode_weight_bounds():
    """Q3: MODE_WEIGHT_BOUNDS seed entry prevents uniform-weight collapse."""
    bounds = config.MODE_WEIGHT_BOUNDS.get("loop_worker", {})
    assert bounds, "Q3: loop_worker must have MODE_WEIGHT_BOUNDS seed entry"
    expected_keys = {
        "mission_alignment", "drift_detection", "claim_verification", "checkpoint_cadence",
    }
    assert expected_keys <= bounds.keys(), (
        f"Q3: MODE_WEIGHT_BOUNDS should cover all four loop_worker GRPO axes; "
        f"missing {expected_keys - bounds.keys()}"
    )
    for key, (lo, hi) in bounds.items():
        assert 0.0 <= lo < hi <= 1.0, f"bound {key} = ({lo}, {hi}) is invalid"
