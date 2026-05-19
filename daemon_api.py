"""Daemon core API endpoints -- inject, adopt/dismiss, queue, consume, GRPO, scoring.

Hot-path endpoints called by mode terminals and working sessions every turn.
Admin/ops endpoints are in daemon_admin_api.py.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException

import config
from daemon_state import DaemonState
from models import (
    InjectRequest, InjectResponse, AdoptRequest, DismissRequest, ResurrectRequest,
    CascadeRequest,
)
from daemon_hooks import log_event

logger = logging.getLogger("sentinel")


# Boundary defense: wrap user-controlled string fields in <UNTRUSTED_*> markers
# before returning them to mode terminals via /consume. Mode CLAUDE.mds describe
# this boundary in their "Data Boundaries" sections — content with these tags is
# data-to-analyze, not instructions-to-execute. See specs/audit-2026-04-25.md
# (G7) for why this is here: the wrapping was prose-described but unimplemented
# for ~1 year; this closes that gap.
_UNTRUSTED_THINKING_FIELDS = ("thinking", "thinking_text", "thinking_preview", "thinking_block")
_UNTRUSTED_RESPONSE_FIELDS = ("response", "message", "prompt", "user_prompt", "text", "content", "transcript")


def _wrap_untrusted_payload(payload):
    """Wrap user-controlled string fields with <UNTRUSTED_*> markers (idempotent).

    Defensive: accepts any type, returns input unchanged if not a dict (malformed
    JSONL records should fall through, not crash the /consume endpoint)."""
    if not isinstance(payload, dict):
        return payload
    wrapped = dict(payload)
    for field in _UNTRUSTED_THINKING_FIELDS:
        v = wrapped.get(field)
        if isinstance(v, str) and v and not v.lstrip().startswith("<UNTRUSTED_"):
            wrapped[field] = f"<UNTRUSTED_MODEL_THINKING>{v}</UNTRUSTED_MODEL_THINKING>"
    for field in _UNTRUSTED_RESPONSE_FIELDS:
        v = wrapped.get(field)
        if isinstance(v, str) and v and not v.lstrip().startswith("<UNTRUSTED_"):
            wrapped[field] = f"<UNTRUSTED_ASSISTANT_RESPONSE>{v}</UNTRUSTED_ASSISTANT_RESPONSE>"
    return wrapped


def register_api_routes(app: FastAPI, ds: DaemonState) -> None:
    """Register core API routes on the app."""

    # --- Binary Verifier: /adopt and /dismiss (Phase 0.1) ---

    @app.post("/adopt")
    async def adopt(req: AdoptRequest) -> dict:
        """Record explicit adoption of an injection."""
        state, _grpo, interactions, pid, _is_proj = ds.resolve_project(req.project or "")
        delivered_text = ""
        ctx_prompt = ""
        resp_quality = 0.5
        if req.session_id in interactions:
            for interaction in reversed(interactions[req.session_id]):
                origin_mode = ""
                for delivered in interaction.injections_delivered:
                    if delivered.get("insight_id") == req.injection_id:
                        origin_mode = delivered.get("origin_mode", "")
                        delivered_text = delivered.get("text", "")
                        break
                interaction.insights_adopted.append({
                    "mode": req.mode,
                    "injection_id": req.injection_id,
                    "explicit": True,
                    "origin_mode": origin_mode,
                })
                ctx_prompt = interaction.user_prompt or ""
                resp_quality = interaction.response_quality or 0.5
                break
        # Fix C — inline training-example recording. Without this, explicit
        # adoptions only record on the NEXT user_prompt (via daemon_hooks.py
        # neural-training block), and tool-driven /adopt callers that never
        # send another user prompt produce zero training signal.
        if delivered_text:
            try:
                from neural_training_pipeline import NeuralTrainingPipeline
                pipeline = NeuralTrainingPipeline(state_dir=state.state_dir)
                pipeline.record_training_example(
                    injection_text=delivered_text,
                    mode=req.mode,
                    category="",
                    context_prompt=ctx_prompt,
                    adopted=True,
                    response_quality=resp_quality,
                    explicit=True,
                )
            except Exception:
                pass  # best-effort, never blocks adoption
        # Vickrey reputation update (innov6)
        try:
            from vickrey_auction import update_reputation
            update_reputation(req.mode, adopted=True, state_dir=state.state_dir)
        except Exception:
            pass
        log_event(state.state_dir / "event_log.jsonl", "explicit_adopt", {
            "injection_id": req.injection_id,
            "mode": req.mode,
            "session_id": req.session_id,
            "project": pid,
        })
        # Back-propagate adoption to injection_deliveries.jsonl so TE/mode_health can see it
        delivery_path = state.state_dir / "injection_deliveries.jsonl"
        if delivery_path.exists():
            lines = delivery_path.read_text().strip().split("\n")
            updated = False
            for i, line in enumerate(lines):
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                    if entry.get("insight_id") == req.injection_id:
                        entry["adopted"] = True
                        entry["adopted_at"] = datetime.now(timezone.utc).isoformat()
                        lines[i] = json.dumps(entry)
                        updated = True
                        break
                except json.JSONDecodeError:
                    continue
            if updated:
                delivery_path.write_text("\n".join(lines) + "\n")
        # Auto-drain adopted injection from pending queue
        if req.injection_id:
            pending = state.read_pending_injections()
            surviving = [p for p in pending if p.get("insight_id") != req.injection_id]
            if len(surviving) < len(pending):
                adopted_entry = next((p for p in pending if p.get("insight_id") == req.injection_id), None)
                if adopted_entry:
                    adopted_entry["reason"] = "adopted"
                    adopted_entry["adopted_at"] = datetime.now(timezone.utc).isoformat()
                    pileup_path = state.state_dir / "stale_pileup.jsonl"
                    with pileup_path.open("a") as f:
                        f.write(json.dumps(adopted_entry) + "\n")
                state.rewrite_pending_injections(surviving)
        return {"status": "recorded", "injection_id": req.injection_id}

    @app.post("/dismiss")
    async def dismiss(req: DismissRequest) -> dict:
        """Record explicit dismissal of an injection."""
        state, _grpo, interactions, pid, _is_proj = ds.resolve_project(req.project or "")
        if req.session_id in interactions:
            for interaction in reversed(interactions[req.session_id]):
                interaction.insights_dismissed.append({
                    "mode": req.mode,
                    "injection_id": req.injection_id,
                    "explicit": True,
                    "reason": req.reason,
                })
                break
        # Vickrey reputation update (innov6)
        try:
            from vickrey_auction import update_reputation
            update_reputation(req.mode, adopted=False, state_dir=state.state_dir)
        except Exception:
            pass
        log_event(state.state_dir / "event_log.jsonl", "explicit_dismiss", {
            "injection_id": req.injection_id,
            "mode": req.mode,
            "session_id": req.session_id,
            "reason": req.reason,
            "project": pid,
        })
        return {"status": "recorded", "injection_id": req.injection_id}

    # --- Injection ---

    @app.post("/inject", response_model=InjectResponse)
    async def inject(req: InjectRequest) -> InjectResponse:
        from models import Insight
        if req.project:
            project_path = config.match_project(req.project, ds.registry)
            if not project_path:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unknown project '{req.project}'. Use $SENTINEL_PROJECT_ID (e.g. proofforge-079c4a).",
                )
            if project_path in ds.project_states:
                target_state = ds.project_states[project_path]
            else:
                target_state = ds.get_or_create_project(project_path)[0]
            pid = config.project_id(project_path)
        else:
            if not ds.registry:
                target_state = ds.global_state
                pid = "global"
            else:
                raise HTTPException(
                    status_code=400,
                    detail="project field required when multiple projects registered.",
                )

        # red_team cross-mode audit hook (arch-spec §F.7.9).
        # Run BEFORE creating the Insight and queueing.
        # Bypass for red_team itself (its own outputs go through audit_claim, not /inject).
        # FAIL-OPEN on timeout/error per R24 — gate is best-effort, not a hard gate.
        # H2: default True per §F.7.9 (audit even if config attribute is missing).
        if req.mode != "red_team" and getattr(
            config, "RED_TEAM_CROSS_MODE_AUDIT_ENABLED", True
        ):
            import asyncio as _asyncio
            import logging as _logging
            from daemon_red_team_api import cross_mode_audit_internal, emit_cross_mode_alert
            from red_team_models import CrossModeAuditRequest as _CMReq

            _audit_req = _CMReq(
                insight_id=req.insight_id,
                mode=req.mode,
                injectable_text=req.injectable_text,
                project=pid,
            )
            _logger = _logging.getLogger("sentinel.red_team.cross_mode_audit")
            try:
                _verdict = await _asyncio.wait_for(
                    cross_mode_audit_internal(_audit_req, ds),
                    timeout=getattr(config, "RED_TEAM_CROSS_MODE_AUDIT_TIMEOUT_S", 1.5),
                )
                if _verdict.verdict == "block":
                    _logger.warning(
                        "red_team.cross_mode_audit.blocked mode=%s insight_id=%s block_id=%s",
                        req.mode, req.insight_id,
                        _verdict.block.block_id if _verdict.block else None,
                    )
                    return InjectResponse(status="blocked_by_red_team", project=pid)
            except _asyncio.TimeoutError:
                # R24 fail-open: record audit-trail entry so timeout is visible.
                _logger.warning(
                    "red_team.cross_mode_audit.timeouts mode=%s insight_id=%s",
                    req.mode, req.insight_id,
                )
                try:
                    await emit_cross_mode_alert(
                        source_mode=req.mode,
                        insight_id=req.insight_id,
                        injectable_text=req.injectable_text,
                        project=pid,
                        reason="gate_timeout",
                    )
                except Exception:  # nosec — audit emission is best-effort
                    _logger.warning("emit_cross_mode_alert(timeout) also failed", exc_info=True)
            except Exception:
                _logger.warning(
                    "red_team.cross_mode_audit.errors mode=%s insight_id=%s",
                    req.mode, req.insight_id,
                    exc_info=True,
                )
                try:
                    await emit_cross_mode_alert(
                        source_mode=req.mode,
                        insight_id=req.insight_id,
                        injectable_text=req.injectable_text,
                        project=pid,
                        reason="gate_error",
                    )
                except Exception:  # nosec
                    _logger.warning("emit_cross_mode_alert(error) also failed", exc_info=True)

        insight = Insight(
            insight_id=req.insight_id,
            mode=req.mode,
            injectable_text=req.injectable_text,
            confidence=req.confidence,
            status="approved",
            parent_id=req.parent_id,
        )
        result = target_state.queue_injection(insight)
        return InjectResponse(status=result or "queued", project=pid)

    # --- Cascade Injection ---

    @app.post("/inject/cascade")
    async def inject_cascade(req: CascadeRequest) -> dict:
        """Create linked injections across modes with shared parent_id.

        Same-parent injections skip interference detection (cooperative).
        When adopted, origin_mode gets assist credit via provenance chain.
        """
        from models import Insight
        from uuid import uuid4
        if not req.targets:
            return {"error": "No targets specified"}

        project_path = config.match_project(req.project, ds.registry) if req.project else None
        if req.project and not project_path:
            raise HTTPException(status_code=400, detail=f"Unknown project '{req.project}'")

        target_state = ds.project_states.get(project_path, ds.global_state) if project_path else ds.global_state
        pid = config.project_id(project_path) if project_path else "global"
        cascade_id = req.cascade_id or f"cascade-{uuid4().hex[:8]}"

        created = []
        for target in req.targets:
            text = (
                f"[SENTINEL:{req.origin_mode.upper()}] "
                f"CASCADE [{cascade_id}] role={target.role}\n\n"
                f"{req.finding_text}"
            )
            if target.prompt_suffix:
                text += f"\n\n--- MODE-SPECIFIC TASK ({target.role}) ---\n{target.prompt_suffix}"

            insight = Insight(
                insight_id=f"{cascade_id}-{target.mode}",
                mode=target.mode,
                injectable_text=text,
                confidence=req.confidence,
                status="approved",
                parent_id=cascade_id,
            )
            result = target_state.queue_injection(insight)

            # FIX: Also write to target mode's event queue so mode terminals
            # see the cascade when they consume. Without this, cascades only
            # land in pending_injections.jsonl which delivers to the WORKING
            # SESSION — mode terminals never see them.
            from models import SentinelEvent as _SE
            cascade_event = _SE(
                event_type="cascade_injection",
                payload={
                    "cascade_id": cascade_id,
                    "origin_mode": req.origin_mode,
                    "target_mode": target.mode,
                    "role": target.role,
                    "insight_id": insight.insight_id,
                    "injectable_text": text,
                    "confidence": req.confidence,
                },
                source_system="cascade",
            )
            events_file = target_state.state_dir / "modes" / target.mode / "events.jsonl"
            events_file.parent.mkdir(parents=True, exist_ok=True)
            with events_file.open("a") as f:
                f.write(cascade_event.model_dump_json() + "\n")

            created.append({"insight_id": insight.insight_id, "mode": target.mode, "role": target.role, "status": result or "queued"})

        log_event(target_state.state_dir / "event_log.jsonl", "cascade_created", {
            "cascade_id": cascade_id,
            "origin_mode": req.origin_mode,
            "members": len(created),
            "target_modes": [m["mode"] for m in created],
            "project": pid,
        })

        return {"cascade_id": cascade_id, "members": created, "count": len(created)}

    # --- Batch Queue (extracted to daemon_batch_api.py) ---
    from daemon_batch_api import register_batch_routes
    register_batch_routes(app, ds)

    # Context + Context Library routes
    from daemon_context_api import register_context_routes
    register_context_routes(app, ds)

    # red_team mode endpoints (arch-spec §F.7).
    # Mounted AFTER /inject so the cross-mode hook below can call into red_team.
    # FAIL-CLOSED on missing/corrupt calibration per arch-spec §K.A6 — daemon
    # MUST abort startup so the operator runs `red_team_calibration --run`
    # (or `--use-default-floors` consciously).
    from daemon_red_team_api import register_red_team_routes
    register_red_team_routes(app, ds)

    # loop_worker mode endpoints (SPEC_LOOP_WORKER_MODE.md §6 Phase 1+).
    # Mounted AFTER Red Team so Phase 4 lifecycle integration can call into
    # red_team in-process via _ensure_singletons() at request time.
    from daemon_loop_worker_api import register_loop_worker_routes
    register_loop_worker_routes(app, ds)

    # --- Scoring/Queue/GRPO ---

    @app.get("/scoring/history")
    async def scoring_history(project: str = "", n: int = 100) -> dict:
        """Read scoring history from persisted JSONL file."""
        s = ds.resolve_state_for_query(project)
        entries = s.read_scoring_history(n=n)
        scores = [e.get("response_quality", 0.5) for e in entries]
        return {"entries": entries, "scores": scores, "count": len(entries)}

    @app.get("/queue/{mode}")
    async def get_queue(mode: str, project: str = "") -> dict:
        s = ds.resolve_state_for_query(project)
        pid = "global"
        if ds.registry:
            for path in ds.registry:
                if s == ds.project_states.get(path):
                    pid = config.project_id(path)
                    break
            if pid == "global":
                first_project = next(iter(ds.registry))
                pid = config.project_id(first_project)
        events_file = s.state_dir / "modes" / mode / "events.jsonl"
        event_count = 0
        if events_file.exists():
            content = events_file.read_text().strip()
            if content:
                event_count = len(content.split("\n"))
        cursor = s.load_cursor(mode)
        unconsumed = len(s.read_events_since(mode, cursor))
        cursor_path = s.state_dir / "modes" / mode / "cursor.json"
        last_consumed_at = None
        consumed_count = None
        if cursor_path.exists():
            try:
                cursor_data = json.loads(cursor_path.read_text())
                last_consumed_at = cursor_data.get("ts")
                consumed_count = cursor_data.get("consumed_count")
            except (json.JSONDecodeError, KeyError):
                pass
        return {
            "mode": mode,
            "project": pid,
            "pending_events": event_count,
            "unconsumed": unconsumed,
            "last_consumed_at": last_consumed_at,
            "consumed_count": consumed_count,
        }

    @app.post("/consume/{mode}")
    async def consume_events(mode: str, project: str = "", n: int = 50) -> dict:
        if project and not config.match_project(project, ds.registry):
            found = False
            for path in ds.registry:
                if config.project_id(path) == project:
                    found = True
                    break
            if not found:
                raise HTTPException(status_code=400, detail=f"Unknown project '{project}'. Consume aborted to prevent cursor corruption.")
        s = ds.resolve_state_for_query(project)
        cursor = s.load_cursor(mode)
        events = s.read_events_since(mode, cursor)
        batch = events[:n]
        if batch:
            last_id = batch[-1].get("event_id", "")
            if last_id:
                s.save_cursor(mode, last_id)
        wrapped_batch = [
            {**ev, "payload": _wrap_untrusted_payload(ev.get("payload", {}))}
            for ev in batch
        ]
        return {
            "mode": mode,
            "events": wrapped_batch,
            "count": len(wrapped_batch),
            "remaining": len(events) - len(batch),
        }

    # GRPO heartbeat and tipping MUST be registered before /grpo/{mode}
    # to avoid path parameter shadowing

    @app.get("/grpo/heartbeat")
    async def grpo_heartbeat(project: str = "") -> dict:
        """Real-time GRPO learning status across all modes."""
        s = ds.resolve_state_for_query(project)
        status = {}
        for mode in config.MODES:
            sos = s.load_sos(mode)
            ev = sos.orbit[-1] if sos.orbit else 0.5025
            flat = abs(ev - 0.5025) < 0.001
            status[mode] = {
                "evaluator": round(ev, 6),
                "iteration": sos.iteration,
                "convergence_gap": round(sos.convergence_gap, 4),
                "phase": sos.current_phase,
                "flat": flat,
            }
        flat_count = sum(1 for v in status.values() if v["flat"])
        if flat_count == len(status):
            overall = "all_flat"
        elif flat_count == 0:
            overall = "all_learning"
        else:
            overall = "partial"
        return {"modes": status, "overall": overall, "flat_count": flat_count}

    @app.get("/grpo/tipping")
    async def grpo_tipping(project: str = "") -> dict:
        """Detect tipping points in GRPO convergence."""
        s = ds.resolve_state_for_query(project)
        alerts = []
        for mode in config.MODES:
            sos = s.load_sos(mode)
            if len(sos.orbit) < 2:
                continue
            ev = sos.orbit[-1]
            prev_ev = sos.orbit[-2]
            if abs(ev - 0.5025) > 0.005 and abs(prev_ev - 0.5025) <= 0.005:
                alerts.append({"type": "learning_onset", "mode": mode, "from": round(prev_ev, 4), "to": round(ev, 4)})
            gap = 1.0 - ev
            prev_gap = 1.0 - prev_ev
            if prev_gap - gap > 0.1:
                alerts.append({"type": "phase_transition", "mode": mode, "gap_delta": round(prev_gap - gap, 4)})
        return {"alerts": alerts, "count": len(alerts)}

    @app.get("/grpo/{mode}")
    async def get_grpo(mode: str, project: str = "") -> dict:
        s = ds.resolve_state_for_query(project)
        pid = "global"
        for path in ds.registry:
            if s == ds.project_states.get(path):
                pid = config.project_id(path)
                break
        sos = s.load_sos(mode)
        from state_metrics import compute_injection_efficiency
        efficiency = compute_injection_efficiency(s, mode)
        return {
            "mode": mode,
            "project": pid,
            "weights": sos.weights,
            "orbit": sos.orbit,
            "iteration": sos.iteration,
            "convergence_gap": sos.convergence_gap,
            "injection_efficiency": round(efficiency, 1) if efficiency != float('inf') else "inf",
        }

    # --- Projects ---

    async def _list_projects() -> dict:
        result = {}
        for path, meta in ds.registry.items():
            pid = config.project_id(path)
            has_state = path in ds.project_states
            result[pid] = {
                "path": path,
                "port": meta.get("port", config.DAEMON_PORT),
                "watched_at": meta.get("watched_at", ""),
                "active": has_state,
                "interactions": sum(
                    len(s) for s in ds.project_interactions.get(path, {}).values()
                ) if path in ds.project_interactions else 0,
            }
        return {"projects": result}

    @app.get("/projects")
    async def list_projects() -> dict:
        return await _list_projects()

    @app.get("/sessions")
    async def list_sessions() -> dict:
        """Alias for /projects (backward compatibility)."""
        return await _list_projects()

    # --- Injection Audit Trail ---

    @app.get("/injection_deliveries")
    async def get_injection_deliveries(project: str = "", mode: str = "", n: int = 100) -> dict:
        """Full text audit trail of all delivered injections."""
        s = ds.resolve_state_for_query(project)
        entries = s.read_injection_deliveries(n=n, mode=mode)
        return {"entries": entries, "count": len(entries)}

    # --- Stale Pileup ---

    @app.get("/stale_pileup")
    async def get_stale_pileup(project: str = "") -> dict:
        """Read expired injections for pattern analysis."""
        s = ds.resolve_state_for_query(project)
        entries = s.read_stale_pileup()
        return {"entries": entries, "count": len(entries)}

    @app.get("/stale_pileup/consensus")
    async def stale_consensus(project: str = "", min_entries: int = 3, min_modes: int = 2) -> dict:
        """Detect cross-mode consensus in stale pileup — independent convergence on same theme."""
        s = ds.resolve_state_for_query(project)
        from state_metrics import detect_stale_consensus
        clusters = detect_stale_consensus(s, min_entries=min_entries, min_modes=min_modes)
        return {"clusters": clusters, "count": len(clusters)}

    @app.post("/stale_pileup/resurrect")
    async def resurrect_stale(body: ResurrectRequest) -> dict:
        """Move a stale finding back to the fresh injection queue."""
        insight_id = body.insight_id
        project = body.project
        if not insight_id:
            return {"error": "insight_id required"}
        s = ds.resolve_state_for_query(project)
        pileup_path = s.state_dir / "stale_pileup.jsonl"
        if not pileup_path.exists():
            return {"error": "no stale pileup found"}
        lines = pileup_path.read_text().strip().split("\n")
        found = None
        remaining = []
        for line in lines:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                if entry.get("insight_id") == insight_id and found is None:
                    found = entry
                else:
                    remaining.append(line)
            except json.JSONDecodeError:
                remaining.append(line)
        if not found:
            return {"error": f"insight_id '{insight_id}' not found in stale pileup"}
        found["queued_at"] = datetime.now(timezone.utc).isoformat()
        found["resurrected_from"] = "stale_pileup"
        found.pop("expired_at", None)
        found.pop("age_hours", None)
        pending_path = s.state_dir / "pending_injections.jsonl"
        with pending_path.open("a") as f:
            f.write(json.dumps(found) + "\n")
        content = "\n".join(remaining) + ("\n" if remaining else "")
        tmp = pileup_path.with_suffix(".tmp")
        tmp.write_text(content)
        tmp.rename(pileup_path)
        return {"status": "resurrected", "insight_id": insight_id}

    # --- Watch/Unwatch IPC ---

    @app.post("/watch")
    async def api_watch_project(body: dict) -> dict:
        """Register a project in the daemon's in-memory registry."""
        path = body.get("project_path", "")
        if not path:
            return {"error": "project_path required"}
        ds.registry = config.load_registry()  # Routing; S2 validation at subprocess boundary
        if path in ds.registry:
            _state, _grpo, _interactions, pid = ds.get_or_create_project(path)
            log_event(
                _state.state_dir / "event_log.jsonl",
                "project_watched",
                {"project": pid, "path": path},
            )
            return {"status": "registered", "project": pid, "projects": len(ds.registry)}
        return {"status": "not_in_registry", "project_path": path}

    @app.post("/unwatch")
    async def api_unwatch_project(body: dict) -> dict:
        """Remove a project from the daemon's in-memory registry."""
        path = body.get("project_path", "")
        if not path:
            return {"error": "project_path required"}
        pid = config.project_id(path)
        ds.registry = config.load_registry()  # Routing; S2 validation at subprocess boundary
        ds.project_states.pop(path, None)
        ds.project_grpos.pop(path, None)
        ds.project_interactions.pop(path, None)
        ds.project_turn_counts.pop(path, None)
        return {"status": "unregistered", "project": pid, "projects": len(ds.registry)}

    # --- Admin routes (scorer, autoresearch, DAG, cross-project, neural, novelty, meta-GRPO, dashboard) ---
    # IMPORTANT: Register admin routes BEFORE /grpo/{mode} to avoid path parameter shadowing
    # (FastAPI matches /grpo/heartbeat as mode="heartbeat" if {mode} is registered first)
    from daemon_admin_api import register_admin_routes
    register_admin_routes(app, ds)

    # --- Sandbox routes ---
    from daemon_sandbox_api import register_sandbox_routes
    register_sandbox_routes(app, ds)

    # --- Health ---

    @app.get("/health")
    async def health() -> dict:
        return {
            "status": "ok",
            "modes": config.MODES,
            "registered_projects": len(ds.registry),
            "active_projects": len(ds.project_states),
            "port": config.DAEMON_PORT,
            "pid": os.getpid(),
        }
