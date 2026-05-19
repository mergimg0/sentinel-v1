"""HTTP endpoints for the Loop Worker mode.

Mounts under /loop_worker/* via register_loop_worker_routes(app, ds), called
from daemon_api.register_api_routes() immediately after Red Team registration.
Bearer-token auth applies via the daemon's existing middleware.

Phase 1 endpoints (this file):
  POST /loop_worker/declare_mission
  POST /loop_worker/update_mission
  GET  /loop_worker/mission

Later phases extend with /drift_report, /emit_checkpoint, /checkpoint.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field, ValidationError

import config
from loop_worker_drift import run_drift_report
from loop_worker_red_team_sync import declare_to_red_team, update_in_red_team
from loop_worker_state import (
    AUTO_MANAGED_FIELDS,
    Checkpoint,
    MissionContract,
    append_checkpoint,
    build_new_contract,
    load_mission,
    read_latest_checkpoint,
    save_mission,
    set_red_team_goal_id,
    stamp_last_checkpoint,
    update_mission as update_mission_contract,
)

logger = logging.getLogger("sentinel.loop_worker.api")


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class DeclareMissionRequest(BaseModel):
    """Body for POST /loop_worker/declare_mission.

    project routes to a project_id via _resolve_pid (falls through to "global"
    when registry is empty). Auto-managed fields (mission_version, declared_at,
    last_updated_at, red_team_goal_id, drift_count, last_checkpoint_at) are set
    by the handler — clients cannot supply them.
    """

    project: Optional[str] = None
    objective: str
    constraints: list[str] = Field(default_factory=list)
    non_goals: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str]
    current_phase: str
    last_verified_evidence: list[dict] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    next_allowed_action: str


class UpdateMissionRequest(BaseModel):
    """Body for POST /loop_worker/update_mission. All non-routing fields optional."""

    project: Optional[str] = None
    objective: Optional[str] = None
    constraints: Optional[list[str]] = None
    non_goals: Optional[list[str]] = None
    acceptance_criteria: Optional[list[str]] = None
    current_phase: Optional[str] = None
    last_verified_evidence: Optional[list[dict]] = None
    open_questions: Optional[list[str]] = None
    next_allowed_action: Optional[str] = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _serialize_validation_error(exc: ValidationError) -> list[dict]:
    """Strip non-JSON-serializable context (e.g., raw ValueError instances)."""
    out: list[dict] = []
    for err in exc.errors():
        out.append(
            {
                "loc": list(err.get("loc", [])),
                "msg": err.get("msg", ""),
                "type": err.get("type", ""),
            }
        )
    return out


def _project_dir(pid: str) -> "Any":
    """Resolve the per-project state directory ($STATE_DIR/projects/<pid>)."""
    from pathlib import Path
    pid = config.validate_pid(pid)
    return Path(config.STATE_DIR) / "projects" / pid


def _maybe_red_team_gate() -> Optional[Any]:
    """Best-effort gate lookup. Returns None when Red Team isn't initialized
    (e.g., test process that hasn't called register_red_team_routes)."""
    try:
        from daemon_red_team_api import _ensure_singletons  # noqa: E402
        gate, _, _ = _ensure_singletons()
        return gate
    except Exception:
        return None


def _resolve_pid(ds: Any, project: Optional[str]) -> str:
    """Resolve project string → pid. Mirrors daemon_red_team_api._resolve_pid:101.

    Falls through to "global" when no registry is present, matching the
    pattern other mode APIs follow.
    """
    if project:
        registry = getattr(ds, "registry", None) or {}
        # Allow callers to pass either a project path matched against registry
        # OR a literal project_id (already-resolved, e.g., "global" or hash-form).
        project_path = config.match_project(project, registry) if registry else None
        if project_path:
            return config.project_id(project_path)
        # Treat as already-resolved project_id (literal). The Loop Worker
        # tests and the auto-consume loop both pass literal pids.
        try:
            return config.validate_pid(project)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not getattr(ds, "registry", None):
        return config.validate_pid("global")
    raise HTTPException(
        status_code=400,
        detail="project field required when multiple projects registered.",
    )


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_loop_worker_routes(app: FastAPI, ds: Any) -> None:
    """Mount Loop Worker endpoints. Called from daemon_api.register_api_routes()."""

    @app.post("/loop_worker/declare_mission")
    async def declare_mission(req: DeclareMissionRequest) -> dict:
        pid = _resolve_pid(ds, req.project)
        body = req.model_dump(exclude={"project"})
        try:
            contract = build_new_contract(pid, body)
        except ValidationError as exc:
            raise HTTPException(
                status_code=422, detail=_serialize_validation_error(exc)
            ) from exc

        # D4: auto-sync to Red Team. On failure, surface warning, don't block.
        goal_id, warning = await declare_to_red_team(
            pid, contract.objective, list(contract.acceptance_criteria),
        )
        contract.red_team_goal_id = goal_id

        save_mission(pid, contract)
        logger.info(
            "loop_worker mission declared project=%s version=%d objective_len=%d goal_id=%s warn=%s",
            pid, contract.mission_version, len(contract.objective),
            goal_id or "-", warning or "-",
        )
        response = contract.model_dump()
        if warning:
            response["red_team_sync_warning"] = warning
        return response

    @app.post("/loop_worker/update_mission")
    async def update_mission(req: UpdateMissionRequest) -> dict:
        pid = _resolve_pid(ds, req.project)
        body = {
            k: v
            for k, v in req.model_dump(exclude_none=True).items()
            if k != "project" and k not in AUTO_MANAGED_FIELDS
        }
        try:
            updated = update_mission_contract(pid, body)
        except ValidationError as exc:
            raise HTTPException(
                status_code=422, detail=_serialize_validation_error(exc)
            ) from exc
        if updated is None:
            raise HTTPException(
                status_code=404,
                detail=f"No mission declared for project {pid!r}; call declare_mission first.",
            )

        # D5: re-sync to Red Team on update.
        goal_id, warning = await update_in_red_team(
            pid, updated.objective, list(updated.acceptance_criteria),
        )
        updated.red_team_goal_id = goal_id

        refreshed = set_red_team_goal_id(pid, updated.mission_version, goal_id)
        if refreshed is not None and refreshed.mission_version == updated.mission_version:
            updated = refreshed
        logger.info(
            "loop_worker mission updated project=%s version=%d phase=%s goal_id=%s warn=%s",
            pid, updated.mission_version, updated.current_phase,
            goal_id or "-", warning or "-",
        )
        response = updated.model_dump()
        if warning:
            response["red_team_sync_warning"] = warning
        return response

    @app.get("/loop_worker/mission")
    async def get_mission(project: str = "") -> dict:
        pid = _resolve_pid(ds, project or None)
        contract = load_mission(pid)
        if contract is None:
            raise HTTPException(
                status_code=404,
                detail=f"No mission declared for project {pid!r}.",
            )
        return contract.model_dump()

    @app.get("/loop_worker/drift_report")
    async def drift_report(project: str = "") -> dict:
        pid = _resolve_pid(ds, project or None)
        contract = load_mission(pid)
        if contract is None:
            raise HTTPException(
                status_code=404,
                detail=f"No mission declared for project {pid!r}; declare_mission first.",
            )
        gate = _maybe_red_team_gate()
        return await run_drift_report(pid, contract, _project_dir(pid), gate=gate)

    @app.post("/loop_worker/emit_checkpoint")
    async def emit_checkpoint(checkpoint: Checkpoint) -> dict:
        # Required: project_id is supplied in the body (per Checkpoint schema).
        pid = _resolve_pid(ds, checkpoint.project_id or None)
        project_dir = _project_dir(pid)

        # 1) Append to checkpoints.jsonl with rotation at 1000 lines.
        append_checkpoint(pid, checkpoint)

        # 2) Stamp last_checkpoint_at on the mission contract (no version bump).
        stamp_last_checkpoint(pid, checkpoint.emitted_at)

        checkpoint_payload = {
            "project_id": pid,
            "mission_version": checkpoint.mission_version,
            "phase": checkpoint.phase,
            "drift_risk": checkpoint.drift_risk,
            "next_action": checkpoint.next_action,
            "stop_condition": checkpoint.stop_condition,
            "emitted_at": checkpoint.emitted_at,
        }

        # 3a) Fan the checkpoint out to every mode's per-mode events.jsonl
        #     queue. /consume/<mode> reads STATE_DIR/projects/<pid>/modes/<mode>/events.jsonl,
        #     NOT event_log.jsonl. Without this fan-out, no other mode would
        #     ever see loop_worker:checkpoint via its /consume cursor — the
        #     spec D9 + I5 requirements would be silently unmet.
        #
        #     Hardening: route failure is FATAL to the response. The local
        #     checkpoint JSONL has already been written and the mission
        #     stamped, but if per-mode fan-out failed, /consume/<other_mode>
        #     will not surface this checkpoint and I5 is broken in flight.
        #     A 500 makes the failure visible so operators inspect rather than
        #     silently lose visibility. Caller should NOT blindly retry —
        #     v0 has no idempotency on the JSONL append, so a retry would
        #     duplicate the checkpoint record. 500 = manual inspection needed.
        try:
            from state import StateManager  # noqa: E402
            from models import SentinelEvent  # noqa: E402
            resolver = getattr(ds, "resolve_project_by_pid", None)
            sm = resolver(pid) if callable(resolver) else StateManager(state_dir=project_dir)
            sm.route_event(SentinelEvent(
                event_type="loop_worker:checkpoint",
                session_id=f"loop_worker_checkpoint:{pid}:{checkpoint.mission_version}",
                payload=checkpoint_payload,
            ))
        except Exception as exc:
            logger.error("loop_worker route_event failed: %s", exc, exc_info=True)
            raise HTTPException(
                status_code=500,
                detail=(
                    "checkpoint persisted locally but per-mode routing failed: "
                    f"{exc}; manual inspection required (do not blindly retry — "
                    "checkpoints.jsonl append is non-idempotent in v0)"
                ),
            ) from exc

        # 3b) Also stamp the cross-mode event_log.jsonl for non-mode telemetry
        #     consumers (admin views, audit). Complements the per-mode fan-out;
        #     does not replace it.
        from daemon_hooks import log_event
        log_event(project_dir / "event_log.jsonl", "loop_worker:checkpoint", checkpoint_payload)

        logger.info(
            "loop_worker checkpoint emitted project=%s phase=%s drift_risk=%s",
            pid, checkpoint.phase, checkpoint.drift_risk,
        )
        return {"status": "ok", "project_id": pid, "emitted_at": checkpoint.emitted_at}

    @app.get("/loop_worker/checkpoint")
    async def get_checkpoint(project: str = "") -> dict:
        pid = _resolve_pid(ds, project or None)
        cp = read_latest_checkpoint(pid)
        if cp is None:
            raise HTTPException(
                status_code=404,
                detail=f"No checkpoints emitted yet for project {pid!r}.",
            )
        return cp.model_dump()

    logger.info(
        "loop_worker routes registered "
        "(declare/update/get/drift_report/emit_checkpoint/checkpoint)"
    )


__all__ = ["register_loop_worker_routes", "DeclareMissionRequest", "UpdateMissionRequest"]
