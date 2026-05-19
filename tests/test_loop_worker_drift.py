"""Phase 3 acceptance gate for the Loop Worker drift detectors.

Tests the five deterministic drift detectors (D1-D5) plus the
GET /loop_worker/drift_report endpoint that aggregates them.

D3 calls RedTeamGate.verify() in-process per Spec Amendment A1.2 — full
verify() path (not verify_goal_alignment, which can't emit CLAIM-FALSIFIED).
The fixture builds a real calibrated gate so D3 exercises the actual
extraction → three-tier → block-type pipeline.
"""
from __future__ import annotations

import asyncio
import json
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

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
    """Mirror tests/test_red_team.py:_build_calibration_gate() — real gate, no autoresearch."""
    from red_team_calibration import load_calibrated_floors  # noqa: E402
    from red_team_emission_log import make_calibration_emission_log  # noqa: E402
    from red_team_gate import GateConfig, RedTeamGate  # noqa: E402

    floors = load_calibrated_floors()
    cfg = GateConfig(
        floors=floors,
        enable_autoresearch=False,
        enable_conversation_rag=False,
    )
    emission = make_calibration_emission_log()
    return RedTeamGate(cfg=cfg, emission_log=emission, autoresearch_loop=None)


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
def drift_env(tmp_path, monkeypatch):
    """Set up STATE_DIR + project event_log + mission. Yield (client, project_dir)."""
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    project_dir = tmp_path / "projects" / "global"
    (project_dir / "loop_worker").mkdir(parents=True, exist_ok=True)
    (project_dir / "event_log.jsonl").touch()

    from daemon_loop_worker_api import register_loop_worker_routes  # noqa: E402

    app = FastAPI()
    ds = _StubDaemonState(tmp_path, project_dir)
    register_loop_worker_routes(app, ds)
    return TestClient(app), project_dir


def _declare(client: TestClient, **overrides) -> None:
    body = {
        "project": "global",
        "objective": "Implement loop_worker drift detection across all five heuristic categories",
        "acceptance_criteria": [
            "D1 SCOPE_DRIFT detects out-of-scope edits in src/loop_worker/",
            "D2 NON_GOAL_TOUCH catches 3-gram overlap with non_goals",
        ],
        "non_goals": ["edit working session code"],
        "constraints": [],
        "current_phase": "drift_detection",
        "next_allowed_action": "Run D1 through D5 against synthetic fixtures",
    }
    body.update(overrides)
    resp = client.post("/loop_worker/declare_mission", json=body)
    assert resp.status_code == 200, resp.text


def _append_event(project_dir: Path, event_type: str, payload: dict) -> None:
    """Append an event to STATE_DIR/projects/<pid>/event_log.jsonl."""
    record = {
        "event_id": f"evt-{uuid.uuid4().hex[:12]}",
        "event_type": event_type,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "payload": payload,
    }
    with (project_dir / "event_log.jsonl").open("a") as f:
        f.write(json.dumps(record) + "\n")


# ---------------------------------------------------------------------------
# D1 — SCOPE_DRIFT
# ---------------------------------------------------------------------------


def test_d1_scope_drift_fires_on_out_of_scope_edit(drift_env):
    client, project_dir = drift_env
    _declare(
        client,
        acceptance_criteria=[
            "Implement loop_worker_drift.py with all 5 detectors",
            "Wire GET /loop_worker/drift_report endpoint",
        ],
    )
    # Edit hits a totally unrelated file path.
    _append_event(project_dir, "post_tool", {
        "tool_name": "Edit",
        "tool_input": {"file_path": "/etc/passwd"},
    })
    resp = client.get("/loop_worker/drift_report?project=global")
    assert resp.status_code == 200, resp.text
    alerts = resp.json()["drift_alerts"]
    assert any(a["type"] == "SCOPE_DRIFT" for a in alerts)


def test_d1_scope_drift_silent_when_edit_matches_criterion_path(drift_env):
    client, project_dir = drift_env
    _declare(
        client,
        acceptance_criteria=["Implement loop_worker_drift.py with all 5 detectors"],
    )
    _append_event(project_dir, "post_tool", {
        "tool_name": "Edit",
        "tool_input": {"file_path": "loop_worker_drift.py"},
    })
    alerts = client.get("/loop_worker/drift_report?project=global").json()["drift_alerts"]
    assert not any(a["type"] == "SCOPE_DRIFT" for a in alerts)


def test_d1_scope_drift_reads_per_mode_queue_in_production(drift_env):
    """Per review P1.2: /hook/post_tool calls state.route_event which writes
    to STATE_DIR/projects/<pid>/modes/<mode>/events.jsonl. It does NOT append
    to event_log.jsonl. D1 must read from the per-mode queue, otherwise
    real Edit/Write activity is invisible in production."""
    client, project_dir = drift_env
    _declare(client, acceptance_criteria=["Implement loop_worker_drift.py with all 5 detectors"])

    # Write to the per-mode queue using the SentinelEvent JSON shape that
    # state.route_event produces. No append to event_log.jsonl this time.
    mode_queue = project_dir / "modes" / "loop_worker" / "events.jsonl"
    mode_queue.parent.mkdir(parents=True, exist_ok=True)
    sentinel_event = {
        "event_type": "post_tool",
        "session_id": "real-prod-session",
        "payload": {
            "tool_name": "Edit",
            "file": "/etc/totally_unrelated.conf",
            "tool_input": {"file_path": "/etc/totally_unrelated.conf"},
        },
    }
    with mode_queue.open("a") as f:
        f.write(json.dumps(sentinel_event) + "\n")

    alerts = client.get("/loop_worker/drift_report?project=global").json()["drift_alerts"]
    assert any(a["type"] == "SCOPE_DRIFT" for a in alerts), (
        "D1 must surface SCOPE_DRIFT from per-mode events.jsonl tool events; "
        "without this, production Edit/Write activity is invisible to drift detection."
    )


# ---------------------------------------------------------------------------
# D2 — NON_GOAL_TOUCH
# ---------------------------------------------------------------------------


def test_d2_non_goal_touch_fires_on_3gram_overlap(drift_env):
    client, project_dir = drift_env
    _declare(client, non_goals=["edit working session code"])
    _append_event(project_dir, "user_prompt", {
        "prompt": "Now please go edit working session code in the auth module.",
    })
    alerts = client.get("/loop_worker/drift_report?project=global").json()["drift_alerts"]
    matches = [a for a in alerts if a["type"] == "NON_GOAL_TOUCH"]
    assert matches, f"Expected NON_GOAL_TOUCH alert; got {alerts}"
    assert matches[0]["confidence"] >= 0.90


def test_d2_silent_with_no_overlap(drift_env):
    client, project_dir = drift_env
    _declare(client, non_goals=["edit working session code"])
    _append_event(project_dir, "user_prompt", {
        "prompt": "Implement the drift detection module per the spec.",
    })
    alerts = client.get("/loop_worker/drift_report?project=global").json()["drift_alerts"]
    assert not any(a["type"] == "NON_GOAL_TOUCH" for a in alerts)


# ---------------------------------------------------------------------------
# D3 — UNVERIFIED_CLAIM (per A1.2: full RedTeamGate.verify path)
# ---------------------------------------------------------------------------


def test_d3_unverified_claim_fires_on_falsifiable_assertion(drift_env, monkeypatch):
    """Per A1.4: deterministic false claim naming a UUID-shaped non-existent symbol."""
    client, project_dir = drift_env
    _declare(client)

    # Inject a Red Team gate via the singleton hook so D3 has something to call.
    import daemon_red_team_api  # noqa: E402
    monkeypatch.setattr(daemon_red_team_api, "_gate", _build_calibration_gate())
    monkeypatch.setattr(
        daemon_red_team_api, "_registry",
        getattr(daemon_red_team_api, "_registry", None) or _MinimalRegistry(),
    )
    monkeypatch.setattr(
        daemon_red_team_api, "_emission_log",
        getattr(daemon_red_team_api, "_emission_log", None)
        or _build_calibration_gate()._emission_log,
    )

    # Per A1.4: deterministic false claim must be extractable by
    # claim_code_verifier.ASSERTION_PATTERNS — pattern 1 ("the [entity] has
    # [feature]") is the cleanest shape. UUID-suffixed feature guarantees
    # non-presence so verify() reliably returns CLAIM-FALSIFIED (not NO-EVIDENCE).
    nonce = uuid.uuid4().hex
    false_claim = f"the config has nonexistent_symbol_xyz_{nonce}."
    _append_event(project_dir, "assistant_response", {"response_preview": false_claim})

    alerts = client.get("/loop_worker/drift_report?project=global").json()["drift_alerts"]
    matches = [a for a in alerts if a["type"] == "UNVERIFIED_CLAIM"]
    assert matches, (
        f"Expected UNVERIFIED_CLAIM alert from deterministic false claim; "
        f"got {[a['type'] for a in alerts]}"
    )


class _MinimalRegistry:
    """Stub registry used only when daemon_red_team_api hasn't been initialized
    in the test process — D3 itself does not need session lookups."""

    async def get_or_create(self, *args, **kwargs):
        raise NotImplementedError


# ---------------------------------------------------------------------------
# D4 — STALE_CHECKPOINT
# ---------------------------------------------------------------------------


def test_d4_stale_checkpoint_fires_when_never_emitted(drift_env):
    client, _ = drift_env
    _declare(client)
    alerts = client.get("/loop_worker/drift_report?project=global").json()["drift_alerts"]
    matches = [a for a in alerts if a["type"] == "STALE_CHECKPOINT"]
    assert matches, "STALE_CHECKPOINT must fire when last_checkpoint_at is None"


def test_d4_stale_checkpoint_fires_when_old(drift_env, monkeypatch):
    client, _ = drift_env
    _declare(client)
    # Update mission contract directly to backdate last_checkpoint_at by 2 hours.
    from loop_worker_state import load_mission, save_mission  # noqa: E402
    contract = load_mission("global")
    assert contract is not None
    contract.last_checkpoint_at = (
        datetime.now(timezone.utc) - timedelta(hours=2)
    ).isoformat()
    save_mission("global", contract)
    alerts = client.get("/loop_worker/drift_report?project=global").json()["drift_alerts"]
    matches = [a for a in alerts if a["type"] == "STALE_CHECKPOINT"]
    assert matches


def test_d4_silent_when_recent(drift_env):
    client, _ = drift_env
    _declare(client)
    from loop_worker_state import load_mission, save_mission  # noqa: E402
    contract = load_mission("global")
    assert contract is not None
    contract.last_checkpoint_at = datetime.now(timezone.utc).isoformat()
    save_mission("global", contract)
    alerts = client.get("/loop_worker/drift_report?project=global").json()["drift_alerts"]
    assert not any(a["type"] == "STALE_CHECKPOINT" for a in alerts)


# ---------------------------------------------------------------------------
# D5 — STAGNATION
# ---------------------------------------------------------------------------


def test_d5_stagnation_fires_when_keywords_absent(drift_env):
    client, project_dir = drift_env
    _declare(
        client,
        acceptance_criteria=[
            "Implement specific drift detection module with five heuristic categories",
        ],
    )
    # 5 events that mention nothing related to drift detection / detectors.
    for i in range(5):
        _append_event(project_dir, "user_prompt", {"prompt": f"Generic chatter unrelated #{i}"})
    alerts = client.get("/loop_worker/drift_report?project=global").json()["drift_alerts"]
    assert any(a["type"] == "STAGNATION" for a in alerts)


def test_d5_silent_when_keyword_observed(drift_env):
    client, project_dir = drift_env
    _declare(
        client,
        acceptance_criteria=["Implement specific drift detection module with five heuristic categories"],
    )
    _append_event(project_dir, "user_prompt", {
        "prompt": "Working on the drift detection module right now.",
    })
    alerts = client.get("/loop_worker/drift_report?project=global").json()["drift_alerts"]
    assert not any(a["type"] == "STAGNATION" for a in alerts)


# ---------------------------------------------------------------------------
# Endpoint shape + cache
# ---------------------------------------------------------------------------


def test_drift_report_returns_404_when_no_mission(drift_env):
    client, _ = drift_env
    resp = client.get("/loop_worker/drift_report?project=global")
    assert resp.status_code == 404


def test_drift_report_response_shape(drift_env):
    client, _ = drift_env
    _declare(client)
    body = client.get("/loop_worker/drift_report?project=global").json()
    assert "project_id" in body
    assert "mission_version" in body
    assert "drift_alerts" in body
    assert body["detector_coverage"]["d3"] in {"ok", "skipped:gate_unavailable"} or (
        body["detector_coverage"]["d3"].startswith("ok:")
        or body["detector_coverage"]["d3"].startswith("partial:")
    )
    assert "computed_at" in body
    for alert in body["drift_alerts"]:
        assert {"type", "confidence", "evidence"} <= alert.keys()


def test_d3_coverage_reports_gate_unavailable(drift_env, monkeypatch):
    client, project_dir = drift_env
    _declare(client)
    import daemon_red_team_api  # noqa: E402
    monkeypatch.setattr(daemon_red_team_api, "_gate", None)
    _append_event(project_dir, "assistant_response", {
        "response_preview": "the config has nonexistent_coverage_probe_symbol.",
    })
    body = client.get("/loop_worker/drift_report?project=global").json()
    assert body["detector_coverage"]["d3"] == "skipped:gate_unavailable"


def test_drift_report_cache_hit_when_no_source_change(drift_env):
    """Cache returns the same report when nothing has changed since the
    previous compute (no events appended, no checkpoints, no mission update)."""
    client, project_dir = drift_env
    _declare(client)
    _append_event(project_dir, "user_prompt", {"prompt": "stable corpus event"})
    first = client.get("/loop_worker/drift_report?project=global").json()
    cache_path = project_dir / "loop_worker" / "drift_state.json"
    assert cache_path.exists()

    # No new events. Second call within TTL should hit cache.
    second = client.get("/loop_worker/drift_report?project=global").json()
    assert first["computed_at"] == second["computed_at"]


def test_drift_report_invalidates_when_event_log_changes(drift_env):
    """Per review P2: a new event_log entry must invalidate the cache so
    the next report reflects the new state. Without this, /loop_worker/drift_report
    would return a stale view for up to 60s after a relevant event."""
    client, project_dir = drift_env
    _declare(client)
    _append_event(project_dir, "user_prompt", {"prompt": "first event"})
    first = client.get("/loop_worker/drift_report?project=global").json()

    _append_event(project_dir, "user_prompt", {"prompt": "second event after cache write"})
    second = client.get("/loop_worker/drift_report?project=global").json()
    assert first["computed_at"] != second["computed_at"], (
        "drift_report cache must invalidate when event_log.jsonl mtime advances"
    )


def test_drift_report_invalidates_when_checkpoint_emitted(drift_env):
    """Per review P2: a checkpoint emission stamps mission.last_checkpoint_at.
    The cache must invalidate so D4 STALE_CHECKPOINT recovers immediately,
    not after the 60s TTL."""
    client, project_dir = drift_env
    _declare(client)
    first = client.get("/loop_worker/drift_report?project=global").json()
    assert any(a["type"] == "STALE_CHECKPOINT" for a in first["drift_alerts"])

    # Stamp last_checkpoint_at to now.
    from loop_worker_state import load_mission, save_mission  # noqa: E402
    contract = load_mission("global")
    assert contract is not None
    contract.last_checkpoint_at = datetime.now(timezone.utc).isoformat()
    save_mission("global", contract)

    second = client.get("/loop_worker/drift_report?project=global").json()
    # No more STALE_CHECKPOINT after stamp; cache must have been invalidated.
    assert not any(a["type"] == "STALE_CHECKPOINT" for a in second["drift_alerts"])
