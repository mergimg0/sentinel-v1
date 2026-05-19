"""Sentinel ForgeStream bridge API — receives ECEF events and meeting results.

Endpoints:
  POST /api/forgestream_event       — individual ECEF event from a live meeting
  POST /api/forgestream_meeting_end — post-meeting synthesis results (E(π), weights)
  GET  /api/forgestream_meta_grpo   — Meta-GRPO² state (Novelty 2B)

Event handlers extracted to forgestream_event_handlers.py (OT ID4).
Meta-GRPO² extracted to forgestream_meta_grpo.py (OT ID4).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from fastapi import FastAPI
from pydantic import BaseModel, Field

import config
from background_lease import LeaseResult, make_backend
from daemon_hooks import log_event
from daemon_state import DaemonState
from models import SentinelEvent, Insight
from forgestream_event_handlers import (
    route_event_to_modes, dispatch_event,
)
from forgestream_meta_grpo import (
    run_forgestream_meta_grpo, get_meta_grpo_state, should_trigger_meta_grpo,
)

logger = logging.getLogger("sentinel")


def _acquire_bridge_lease(operation: str) -> tuple[object | None, LeaseResult]:
    if config.FORGESTREAM_TEST_MODE:
        return None, LeaseResult(True, "forgestream.bridge", "test", "claude", 0, "active", None, "test mode")
    backend = make_backend()
    lease = backend.acquire(
        "forgestream.bridge",
        f"forgestream {operation}",
        {"operation": operation},
    )
    if lease.acquired:
        backend.record_job_run(
            "forgestream.bridge",
            lease.fencing_token,
            "started",
            {"operation": operation},
        )
    return backend, lease


def _finish_bridge_lease(backend: object | None, lease: LeaseResult, operation: str, status: str = "succeeded") -> None:
    if backend is None or not lease.acquired:
        return
    backend.record_job_run(
        "forgestream.bridge",
        lease.fencing_token,
        status,
        {"operation": operation},
    )
    if status == "succeeded":
        backend.heartbeat(lease)


class ForgeStreamEventRequest(BaseModel):
    event: dict = Field(default_factory=dict)
    project_path: str = ""


class ForgeStreamMeetingStartRequest(BaseModel):
    project_path: str = ""
    meeting_name: str = ""
    session_id: str = ""
    timestamp: str = ""


class ForgeStreamMeetingEndRequest(BaseModel):
    project_path: str = ""
    meeting_name: str = ""
    e_meso: float = 0.0
    meeting_count: int = 0
    weights: dict = Field(default_factory=dict)
    rapport_weights: dict = Field(default_factory=dict)
    claim_count: int = 0
    consensus_claim_count: int = 0
    bottleneck_count: int = 0
    timestamp: str = ""
    batch_id: str = ""


_MEETING_ACTIVE_TTL_HOURS = 4


def register_forgestream_routes(app: FastAPI, ds: DaemonState) -> None:
    """Register ForgeStream bridge routes on the Sentinel daemon."""

    @app.post("/api/forgestream_meeting_start")
    async def forgestream_meeting_start(req: ForgeStreamMeetingStartRequest) -> dict:
        """Record meeting start — stamps attribution window for meeting_end."""
        if not _bridge_enabled():
            return {"status": "bridge_disabled"}

        state, _grpo, _interactions, pid, is_proj = ds.resolve_project(req.project_path)
        if not is_proj:
            return {"status": "unknown_project"}

        backend, lease = _acquire_bridge_lease("meeting_start")
        if not lease.acquired:
            return {"status": "standby", "unit_id": "forgestream.bridge", "reason": lease.message}

        stamp = {
            "meeting_name": req.meeting_name,
            "session_id": req.session_id,
            "start_turn": state._turn_count,
            "started_at": req.timestamp or datetime.now(timezone.utc).isoformat(),
            "project": pid,
        }
        stamp_path = state.state_dir / "forgestream_meeting_active.json"
        stamp_path.write_text(json.dumps(stamp, indent=2))

        log_event(state.state_dir / "event_log.jsonl", "forgestream_meeting_start", stamp)

        # Novelty 3: Generate meeting prep injection on meeting start
        try:
            from meeting_prep import MeetingPrepEngine
            prep = MeetingPrepEngine(state.state_dir)
            prep_insight = prep.generate_prep_injection()
            if prep_insight:
                state.queue_injection(prep_insight)
                logger.info("Meeting prep injection queued")
        except Exception:
            pass  # Best-effort

        logger.info("ForgeStream meeting started: %s (session=%s, turn=%d)",
                     req.meeting_name, req.session_id, state._turn_count)
        _finish_bridge_lease(backend, lease, "meeting_start")
        return {"status": "started", "start_turn": state._turn_count, "project": pid}

    @app.post("/api/forgestream_event")
    async def forgestream_event(req: ForgeStreamEventRequest) -> dict:
        """Receive a ForgeStream ECEF event and route to mode queues."""
        if not _bridge_enabled():
            return {"status": "bridge_disabled"}

        state, _grpo, _interactions, pid, is_proj = ds.resolve_project(req.project_path)
        if not is_proj:
            return {"status": "unknown_project"}

        backend, lease = _acquire_bridge_lease("event")
        if not lease.acquired:
            return {"status": "standby", "unit_id": "forgestream.bridge", "reason": lease.message}

        ev_data = req.event
        sentinel_event = SentinelEvent(
            event_id=ev_data.get("event_id", ""),
            event_type=ev_data.get("event_type", "forgestream_unknown"),
            session_id=ev_data.get("session_id", ""),
            timestamp=datetime.fromisoformat(ev_data["timestamp"])
            if "timestamp" in ev_data
            else datetime.now(timezone.utc),
            payload=ev_data.get("payload", {}),
            source_system="forgestream",
            event_batch_id=ev_data.get("event_batch_id", ""),
        )

        fs_type = sentinel_event.payload.get("forgestream_type", "")
        routed_to = route_event_to_modes(state, sentinel_event, fs_type)
        dispatch_event(state, sentinel_event, fs_type)

        log_event(state.state_dir / "event_log.jsonl", "forgestream_event", {
            "fs_type": fs_type, "routed_to": routed_to,
            "project": pid, "event_id": sentinel_event.event_id,
        })

        _finish_bridge_lease(backend, lease, "event")
        return {"status": "routed", "modes": routed_to, "project": pid}

    @app.post("/api/forgestream_meeting_end")
    async def forgestream_meeting_end(req: ForgeStreamMeetingEndRequest) -> dict:
        """Receive post-meeting synthesis results for cross-system scoring."""
        if not _bridge_enabled():
            return {"status": "bridge_disabled"}

        state, _grpo, interactions, pid, is_proj = ds.resolve_project(req.project_path)
        if not is_proj:
            return {"status": "unknown_project"}

        backend, lease = _acquire_bridge_lease("meeting_end")
        if not lease.acquired:
            return {"status": "standby", "unit_id": "forgestream.bridge", "reason": lease.message}

        meeting_result = {
            "meeting_name": req.meeting_name,
            "e_meso": req.e_meso,
            "meeting_count": req.meeting_count,
            "weights": req.weights,
            "rapport_weights": req.rapport_weights,
            "claim_count": req.claim_count,
            "consensus_claim_count": req.consensus_claim_count,
            "bottleneck_count": req.bottleneck_count,
            "batch_id": req.batch_id,
        }

        # Write meeting result (capped at 200 entries)
        from injection_helpers import append_capped
        meetings_log = state.state_dir / "forgestream_meetings.jsonl"
        entry = json.dumps({
            **meeting_result,
            "timestamp": req.timestamp or datetime.now(timezone.utc).isoformat(),
        })
        append_capped(meetings_log, entry, max_entries=200)

        # Read meeting_active stamp — narrow attribution to meeting session
        stamp_path = state.state_dir / "forgestream_meeting_active.json"
        meeting_session_id = _read_meeting_stamp(stamp_path)

        # Attribute meeting quality as delayed reward
        from scoring import attribute_meeting_quality
        deliveries_file = state.state_dir / "injection_deliveries.jsonl"
        scoped_interactions = interactions
        if meeting_session_id and meeting_session_id in interactions:
            scoped_interactions = {meeting_session_id: interactions[meeting_session_id]}
        credit_count = attribute_meeting_quality(
            scoped_interactions, deliveries_file, req.e_meso,
            state_dir=state.state_dir,
        )
        if credit_count > 0:
            logger.info("ForgeStream meeting quality: credited %d deliveries (session=%s)",
                        credit_count, meeting_session_id or "all")

        # Meta-GRPO² cycle (adaptive trigger frequency — Novelty 2C)
        if should_trigger_meta_grpo(state, req.meeting_count):
            try:
                run_forgestream_meta_grpo(state, req.e_meso, req.meeting_count)
            except Exception as exc:
                logger.warning("ForgeStream meta-GRPO failed: %s", exc)

        # Novelty 5: Check rapport trends and generate coaching injection
        try:
            from rapport_store import RapportStore
            store = RapportStore(state.state_dir)
            coaching_insight = store.generate_coaching_injection()
            if coaching_insight:
                state.queue_injection(coaching_insight)
                logger.info("Rapport coaching injection queued")
        except Exception:
            pass  # Best-effort

        # Emit meeting-end event to coach mode
        coach_event = SentinelEvent(
            event_type="forgestream_meeting_end",
            payload=meeting_result,
            source_system="forgestream",
            event_batch_id=req.batch_id,
        )
        events_file = state.state_dir / "modes" / "coach" / "events.jsonl"
        events_file.parent.mkdir(parents=True, exist_ok=True)
        from injection_helpers import append_capped as _ac
        _ac(events_file, coach_event.model_dump_json(), max_entries=500)

        log_event(state.state_dir / "event_log.jsonl", "forgestream_meeting_end", {
            "project": pid, "e_meso": req.e_meso,
            "meeting_name": req.meeting_name,
            "meeting_count": req.meeting_count, "claim_count": req.claim_count,
        })

        logger.info("ForgeStream meeting end: %s E(π)=%.3f claims=%d (project=%s)",
                     req.meeting_name, req.e_meso, req.claim_count, pid)

        _finish_bridge_lease(backend, lease, "meeting_end")
        return {"status": "recorded", "project": pid, "e_meso": req.e_meso}

    @app.get("/api/forgestream_meta_grpo")
    async def forgestream_meta_grpo_endpoint(project: str = "") -> dict:
        """Expose Meta-GRPO² state for observability (Novelty 2B)."""
        state = ds.resolve_state_for_query(project)
        return get_meta_grpo_state(state)

    # --- Test Mode Endpoints (only registered when FORGESTREAM_TEST_MODE=true) ---
    if config.FORGESTREAM_TEST_MODE:
        @app.post("/test/forgestream_seed")
        async def forgestream_test_seed(project: str = "") -> dict:
            """Seed test state with fixture data (TEST_MODE only)."""
            state = ds.resolve_state_for_query(project)
            from tests.forgestream_fixtures import ForgeStreamFixtures
            fixtures = ForgeStreamFixtures()
            fixtures.seed_state_dir(state.state_dir, n_meetings=10)
            return {"status": "seeded", "meetings": 10}

        @app.post("/test/forgestream_reset")
        async def forgestream_test_reset(project: str = "") -> dict:
            """Reset ForgeStream test state (TEST_MODE only)."""
            state = ds.resolve_state_for_query(project)
            for f in ["forgestream_meetings.jsonl", "forgestream_meeting_active.json",
                       "forgestream_meta_params.json", "causal_chains.jsonl",
                       "rapport_history.jsonl", "seed_cascades.jsonl"]:
                p = state.state_dir / f
                if p.exists():
                    p.unlink()
            return {"status": "reset"}


def _bridge_enabled() -> bool:
    """Check if ForgeStream bridge accepts requests.

    TEST_MODE force-enables acceptance so endpoints return data from
    fixtures (seeded via /test/forgestream_seed) instead of 'bridge_disabled'.
    Routes are registered in daemon.py when BRIDGE_ENABLED OR TEST_MODE.
    """
    if config.FORGESTREAM_TEST_MODE:
        return True
    return config.FORGESTREAM_BRIDGE_ENABLED


def _read_meeting_stamp(stamp_path) -> str | None:
    """Read meeting_active stamp and return session_id if valid.

    Idempotent: marks the stamp as consumed instead of deleting it.
    Second call returns the same session_id (not None).
    Stale stamps (older than TTL) are deleted.
    """
    if not stamp_path.exists():
        return None
    try:
        stamp = json.loads(stamp_path.read_text())

        # Check staleness
        stamp_time = datetime.fromisoformat(
            stamp.get("started_at", "").replace("Z", "+00:00")
        )
        age_hours = (datetime.now(timezone.utc) - stamp_time).total_seconds() / 3600
        if age_hours > _MEETING_ACTIVE_TTL_HOURS:
            logger.warning("Stale meeting_active stamp (%.1fh old) — deleting", age_hours)
            stamp_path.unlink(missing_ok=True)
            return None

        session_id = stamp.get("session_id")

        # Mark consumed instead of deleting — idempotent on retry
        if "consumed_at" not in stamp:
            stamp["consumed_at"] = datetime.now(timezone.utc).isoformat()
            stamp_path.write_text(json.dumps(stamp, indent=2))

        return session_id
    except Exception:
        logger.warning("Could not read meeting_active stamp", exc_info=True)
        return None
