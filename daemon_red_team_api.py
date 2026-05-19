"""HTTP endpoints for red_team. Per arch-spec §F.7.

Mounts all red-team-specific endpoints via the established
`register_*_routes(app, ds)` pattern. Bearer-token auth applies (the daemon's
core middleware enforces it for non-/health, non-/hook/* endpoints).

Singletons established at registration time:
- _gate: RedTeamGate
- _registry: SessionRegistry
- _emission_log: EmissionLog
- _executor: ThreadPoolExecutor

The cross-mode hook in daemon_api.py:182 (/inject) calls
`cross_mode_audit_internal()` directly (no HTTP boundary).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException

import config
from red_team_calibration import load_calibrated_floors
from red_team_emission_log import EmissionLog
from red_team_gate import GateConfig, RedTeamGate
from red_team_models import (
    AuditClaimRequest,
    AuditClaimResponse,
    AuditWorkproductRequest,
    AuditWorkproductResponse,
    CalibrationFloors,
    CoverageResponse,
    CrossModeAuditRequest,
    CrossModeAuditResponse,
    DeclareGoalRequest,
    DeclareGoalResponse,
    GateRequest,
    RedTeamBlock,
    RetractRequest,
    RetractResponse,
    UpdateGoalRequest,
    UpdateGoalResponse,
)
from red_team_renderer import render
from red_team_session import GoalContext, SessionRegistry

logger = logging.getLogger("sentinel.red_team.api")

# Module-level singletons set during register_red_team_routes()
_gate: Optional[RedTeamGate] = None
_registry: Optional[SessionRegistry] = None
_emission_log: Optional[EmissionLog] = None
_executor: Optional[ThreadPoolExecutor] = None
_state_dir: Optional[Path] = None
# H4: mode_metadata cache populated at startup; never re-read from disk on hot path.
_mode_metadata_cache: dict[str, dict] = {}
# H5: whitelist of allowed mode slugs to prevent path-traversal in _read_mode_metadata.
_ALLOWED_MODE_SLUGS: frozenset[str] = frozenset()


# Verifiable-noun heuristic for /declare_goal validation (R8).
# Per spec §F.7.1: verb list is bounded — no "uses/contains/supports/provides"
# (those match aspirational text trivially and weaken R8 mitigation).
_VERB_PATTERN = re.compile(
    r"\b(must|will|should|implements?|deploys?|exposes?|receives?|"
    r"writes?|reads?|emits?|prevents?|blocks?|verif(?:y|ies)|"
    r"refutes?|tests?|builds?)\b",
    re.IGNORECASE,
)


def _is_acceptable_goal(text: str) -> tuple[bool, str]:
    """R8 validation: ≥50 chars stripped + at least one verifiable noun."""
    stripped = text.strip()
    if len(stripped) < 50:
        return False, "too_short"
    if not _VERB_PATTERN.search(stripped):
        return False, "no_verifiable_noun"
    # At least one noun-like token (≥3 chars, alphanumeric, not a stopword)
    stopwords = {"the", "and", "for", "with", "this", "that", "these", "those"}
    tokens = [
        t for t in re.findall(r"\b[A-Za-z][A-Za-z0-9_]{2,}\b", stripped)
        if t.lower() not in stopwords
    ]
    if not tokens:
        return False, "no_verifiable_noun"
    return True, ""


def _resolve_pid(ds: Any, project: Optional[str]) -> tuple[str, Any]:
    """Resolve project string → (pid, target_state). Mirrors daemon_api.py:186-205."""
    if project:
        try:
            config.validate_pid(project)
        except ValueError:
            # If it is not a pid, it must resolve as a registered project path.
            pass
        project_path = config.match_project(project, ds.registry)
        if not project_path:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown project '{project}'. Use $SENTINEL_PROJECT_ID.",
            )
        if project_path in ds.project_states:
            target_state = ds.project_states[project_path]
        else:
            target_state = ds.get_or_create_project(project_path)[0]
        return config.validate_pid(config.project_id(project_path)), target_state
    if not ds.registry:
        return config.validate_pid("global"), ds.global_state
    raise HTTPException(
        status_code=400,
        detail="project field required when multiple projects registered.",
    )


def _ensure_singletons() -> tuple[RedTeamGate, SessionRegistry, EmissionLog]:
    if _gate is None or _registry is None or _emission_log is None:
        raise HTTPException(
            status_code=503, detail="red_team subsystem not initialized"
        )
    return _gate, _registry, _emission_log


def register_red_team_routes(app: FastAPI, ds: Any) -> None:
    """Mount all red-team endpoints. Called from daemon_api.register_api_routes()."""
    global _gate, _registry, _emission_log, _executor, _state_dir
    global _mode_metadata_cache, _ALLOWED_MODE_SLUGS

    state_dir = Path(getattr(ds, "state_dir", config.STATE_DIR))
    state_dir.mkdir(parents=True, exist_ok=True)
    _state_dir = state_dir

    # H5: whitelist of allowed mode slugs (config.MODES + ALL_MODES + literal "red_team").
    allowed = set(getattr(config, "MODES", [])) | set(getattr(config, "ALL_MODES", []))
    allowed.add("red_team")
    _ALLOWED_MODE_SLUGS = frozenset(allowed)

    # H4: pre-populate mode_metadata cache at startup (per spec §F.7.5 step 1).
    _mode_metadata_cache = {}
    for mode_slug in _ALLOWED_MODE_SLUGS:
        candidate = (
            config.SENTINEL_HOME / "modes"
            / mode_slug.replace("_", "-")
            / "data" / "mode_metadata.json"
        )
        if candidate.exists():
            try:
                with candidate.open() as f:
                    _mode_metadata_cache[mode_slug] = json.load(f)
            except (OSError, ValueError) as e:
                logger.warning("mode_metadata read error mode=%s: %s", mode_slug, e)
                _mode_metadata_cache[mode_slug] = {}
        else:
            _mode_metadata_cache[mode_slug] = {}
    logger.info("mode_metadata cache populated: %d entries", len(_mode_metadata_cache))

    # FAIL-CLOSED on missing/corrupt calibration per arch-spec §F.6 / §K.A6.
    # The R16 escape valve is `python3 -m red_team_calibration --use-default-floors`,
    # which writes a flagged calibration.json that the loader accepts with a
    # warning. We do NOT silently auto-fall-back here — daemon startup MUST
    # abort so the operator runs the escape command consciously.
    floors = load_calibrated_floors()  # raises FileNotFoundError or ValueError on missing/corrupt

    _executor = ThreadPoolExecutor(
        max_workers=int(os.environ.get("RED_TEAM_EXECUTOR_WORKERS", "8"))
    )
    emission_dir = state_dir / "red_team_emissions"
    emission_dir.mkdir(parents=True, exist_ok=True)
    _emission_log = EmissionLog(path=emission_dir / "default.jsonl", fsync=True)
    _registry = SessionRegistry(state_dir=state_dir)

    # autoresearch and conversation_rag are constructed lazily — they are
    # available in the daemon process via daemon_state but the gate only needs
    # them on first verify call. For Day 5 we wire in optional pass-through.
    autoresearch_loop = getattr(ds, "autoresearch_loop", None)

    _gate = RedTeamGate(
        cfg=GateConfig(
            floors=floors,
            enable_autoresearch=False,  # Day 5: keep async surface minimal; enable later
            enable_conversation_rag=False,
        ),
        emission_log=_emission_log,
        autoresearch_loop=autoresearch_loop,
        executor=_executor,
    )

    logger.info(
        "red_team routes registered (in_project_floor=%.2f, default=%s)",
        floors.in_project_floor, floors.is_default_floors,
    )

    # ------------------------------------------------------------------
    # /red_team/declare_goal (I13)
    # ------------------------------------------------------------------

    @app.post("/red_team/declare_goal", response_model=DeclareGoalResponse)
    async def declare_goal(req: DeclareGoalRequest) -> DeclareGoalResponse:
        gate, registry, _ = _ensure_singletons()
        pid, _target_state = _resolve_pid(ds, req.project)
        normalized = req.goal_text.strip()

        ok, reason = _is_acceptable_goal(normalized)
        if not ok and not req.force_vague:
            return DeclareGoalResponse(accepted=False, reason=reason)

        invocation_context = (
            "in_project" if req.project else "standalone_no_goal_yet"
        )
        if normalized:
            invocation_context = "in_project" if req.project else "standalone"

        session = await registry.get_or_create(
            req.session_id, pid, invocation_context
        )
        async with session._lock:
            now = datetime.now(timezone.utc)
            session.goal_context = GoalContext(
                text=normalized,
                goal_id=uuid.uuid4().hex,
                declared_at=now,
                last_updated=now,
            )

        if req.force_vague and not ok:
            logger.info(
                "force_vague_override session=%s reason=%s text_len=%d",
                req.session_id, reason, len(normalized),
            )

        return DeclareGoalResponse(
            accepted=True,
            goal_id=session.goal_context.goal_id,
            normalized_text=normalized,
            reason="force_vague_override" if req.force_vague and not ok else None,
        )

    # ------------------------------------------------------------------
    # /red_team/audit_claim (I14)
    # ------------------------------------------------------------------

    @app.post("/red_team/audit_claim", response_model=AuditClaimResponse)
    async def audit_claim(req: AuditClaimRequest) -> AuditClaimResponse:
        # M7: end-to-end elapsed_ms (gate verify + alignment + emission), not gate-only.
        _t0 = time.perf_counter_ns()
        gate, registry, _ = _ensure_singletons()
        pid, _target_state = _resolve_pid(ds, req.project)
        invocation_context = "in_project" if req.project else "standalone"

        session = await registry.get_or_create(
            req.session_id, pid, invocation_context
        )
        if not session.is_initialized():
            ts = datetime.now(timezone.utc)
            no_goal_block = RedTeamBlock(
                block_type="NO-GOAL-DECLARED",
                block_id=f"rt-{uuid.uuid4().hex}",
                session_id=req.session_id,
                timestamp=ts,
                claim_text=req.claim_text[:512],
                evidence=[],
                confidence=0.0,
                paste_safety="none",
                verification_paths=[],
                audit_log_ref=-1,
                source_speaker=req.source_mode or "user",
                floor_used=0.0,
            )
            return AuditClaimResponse(
                blocks=[no_goal_block],
                rendered=[render(no_goal_block)],
                elapsed_ms=0,
            )

        gate_req = GateRequest(
            session_id=req.session_id,
            project_id=pid,
            candidate_text=req.claim_text,
            source_speaker=req.source_mode or "user",
            invocation_context=invocation_context,  # type: ignore[arg-type]
            candidate_claim_hint=req.candidate_claim_hint,
            goal_excerpt_hint=req.goal_excerpt_hint,
        )
        resp = await gate.verify(session=session, request=gate_req)

        # Tier-1 goal-alignment (per v2.1 §2.6) — runs after gate verdict.
        if session.goal_context is not None:
            alignment_block = gate.verify_goal_alignment(
                goal_text=session.goal_context.text,
                claim_text=req.claim_text,
                cited_excerpt=req.goal_excerpt_hint,
                session_id=req.session_id,
                source_speaker=req.source_mode or "user",
            )
            if alignment_block is not None:
                # Atomically emit so audit_log_ref binds correctly
                seq = await _emission_log.append_atomic(alignment_block)  # type: ignore[union-attr]
                alignment_block = alignment_block.model_copy(
                    update={"audit_log_ref": seq}
                )
                resp.blocks.append(alignment_block)

        rendered = [render(b) for b in resp.blocks]
        # M7: end-to-end elapsed including alignment + emission, not gate-only.
        elapsed_total_ms = (time.perf_counter_ns() - _t0) // 1_000_000
        return AuditClaimResponse(
            blocks=resp.blocks, rendered=rendered, elapsed_ms=elapsed_total_ms,
        )

    # ------------------------------------------------------------------
    # /red_team/audit_workproduct (I15)
    # ------------------------------------------------------------------

    @app.post("/red_team/audit_workproduct", response_model=AuditWorkproductResponse)
    async def audit_workproduct(req: AuditWorkproductRequest) -> AuditWorkproductResponse:
        gate, registry, _ = _ensure_singletons()
        pid, _target_state = _resolve_pid(ds, req.project)
        invocation_context = "in_project" if req.project else "standalone"

        session = await registry.get_or_create(
            req.session_id, pid, invocation_context
        )
        if not session.is_initialized():
            ts = datetime.now(timezone.utc)
            no_goal_block = RedTeamBlock(
                block_type="NO-GOAL-DECLARED",
                block_id=f"rt-{uuid.uuid4().hex}",
                session_id=req.session_id,
                timestamp=ts,
                claim_text=req.workproduct_text[:512],
                evidence=[],
                confidence=0.0,
                paste_safety="none",
                verification_paths=[],
                audit_log_ref=-1,
                source_speaker="user",
                floor_used=0.0,
            )
            return AuditWorkproductResponse(
                blocks=[no_goal_block],
                rendered=[render(no_goal_block)],
                elapsed_ms=0,
            )

        # Chunk on sentence boundaries; max 8KB per chunk
        chunks = _split_workproduct(req.workproduct_text, max_chunk=8192)
        all_blocks: list[RedTeamBlock] = []
        t0 = time.perf_counter_ns()
        for chunk in chunks:
            gate_req = GateRequest(
                session_id=req.session_id,
                project_id=pid,
                candidate_text=chunk,
                source_speaker="user",
                invocation_context=invocation_context,  # type: ignore[arg-type]
            )
            r = await gate.verify(session=session, request=gate_req)
            all_blocks.extend(r.blocks)
        elapsed_ms = (time.perf_counter_ns() - t0) // 1_000_000
        rendered = [render(b) for b in all_blocks]
        return AuditWorkproductResponse(
            blocks=all_blocks, rendered=rendered, elapsed_ms=elapsed_ms,
        )

    # ------------------------------------------------------------------
    # /red_team/retract (I16) — symmetric, no user_pushback_text field
    # ------------------------------------------------------------------

    @app.post("/red_team/retract", response_model=RetractResponse)
    async def retract(req: RetractRequest) -> RetractResponse:
        gate, registry, emission_log = _ensure_singletons()
        pid, _target_state = _resolve_pid(ds, req.project)

        # M4: bounded read per spec §F.7.4 ("bounded to last 1000 blocks").
        # Compute since_seq so we read only the tail of the emission log.
        current = emission_log.current_seq
        since = max(0, current - 1000)
        recent = await emission_log.read_all(since_seq=since)
        original = next((b for b in recent if b.block_id == req.claim_id), None)
        if original is None:
            return RetractResponse(
                retracted=False, reason="claim_id_unknown",
                counter_evidence_blocks=[],
            )

        session = await registry.get_or_create(
            original.session_id, pid, "in_project"
        )
        async with session._lock:
            if not session.begin_reentrancy():
                return RetractResponse(
                    retracted=False, reason="reentrancy_exceeded",
                    counter_evidence_blocks=[],
                )

        try:
            counter_req = GateRequest(
                session_id=original.session_id,
                project_id=pid,
                candidate_text=req.counter_evidence_text,
                source_speaker="user_counter_evidence",
                invocation_context="in_project",
                skip_reentrancy_guard=True,
            )
            counter_resp = await gate.verify(session=session, request=counter_req)
        finally:
            async with session._lock:
                session.end_reentrancy()

        # Did counter-evidence reach the floor with a verdict that contradicts original?
        floor = gate.cfg.floors.in_project_floor
        decisive = next(
            (
                b for b in counter_resp.blocks
                if b.block_type in ("CLAIM-VERIFIED", "CLAIM-FALSIFIED")
                and b.confidence >= floor
            ),
            None,
        )

        if decisive is None:
            # User-pushback-noted; original verdict stays
            ts = datetime.now(timezone.utc)
            note = RedTeamBlock(
                block_type="USER-PUSHBACK-NOTED",
                block_id=f"rt-{uuid.uuid4().hex}",
                session_id=original.session_id,
                timestamp=ts,
                claim_text=req.counter_evidence_text[:512],
                evidence=[],
                confidence=0.0,
                paste_safety="none",
                verification_paths=[],
                audit_log_ref=original.audit_log_ref,
                source_speaker="user",
                floor_used=floor,
            )
            await emission_log.append_atomic(note)
            return RetractResponse(
                retracted=False, reason="counter_evidence_below_floor",
                counter_evidence_blocks=counter_resp.blocks,
            )

        # Override: emit a new block referencing the original
        return RetractResponse(
            retracted=True,
            new_block_id=decisive.block_id,
            counter_evidence_blocks=counter_resp.blocks,
        )

    # ------------------------------------------------------------------
    # /red_team/cross_mode_audit (I17) — also exposed for testing
    # ------------------------------------------------------------------

    @app.post("/red_team/cross_mode_audit", response_model=CrossModeAuditResponse)
    async def cross_mode_audit(req: CrossModeAuditRequest) -> CrossModeAuditResponse:
        return await cross_mode_audit_internal(req, ds)

    # ------------------------------------------------------------------
    # /red_team/coverage (I18)
    # ------------------------------------------------------------------

    @app.get("/red_team/coverage", response_model=CoverageResponse)
    async def coverage(project: Optional[str] = None) -> CoverageResponse:
        gate, _, emission_log = _ensure_singletons()
        all_blocks = await emission_log.read_all(since_seq=0)
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        last24h = [b for b in all_blocks if b.timestamp >= cutoff]
        total = len(last24h)
        by_type: dict[str, int] = {}
        for b in last24h:
            by_type[b.block_type] = by_type.get(b.block_type, 0) + 1

        claim_total = (
            by_type.get("CLAIM-FALSIFIED", 0)
            + by_type.get("CLAIM-VERIFIED", 0)
            + by_type.get("CLAIM-PROVISIONAL", 0)
            + by_type.get("NO-EVIDENCE", 0)
        )
        claim_opacity = by_type.get("NO-EVIDENCE", 0) / max(claim_total, 1)
        goal_opacity = by_type.get("NO-GOAL-EVIDENCE", 0) / max(
            claim_total + by_type.get("NO-GOAL-EVIDENCE", 0), 1
        )
        refusal = (
            by_type.get("NO-EVIDENCE", 0) + by_type.get("NO-GOAL-EVIDENCE", 0)
        ) / max(total, 1)

        accuracy_p = gate.cfg.floors.precision_at_floor.get("in_project", 0.0)
        accuracy_r = gate.cfg.floors.recall_at_floor.get("in_project", 0.0)

        return CoverageResponse(
            claim_opacity_rate=claim_opacity,
            goal_opacity_rate=goal_opacity,
            refusal_rate=refusal,
            emission_compliance_rate=1.0,  # populated by check_emission_compliance
            accuracy_p=accuracy_p,
            accuracy_r=accuracy_r,
            floors=gate.cfg.floors,
            measured_at=datetime.now(timezone.utc),
        )

    # ------------------------------------------------------------------
    # /red_team/audit_log/{session_id} (I19)
    # ------------------------------------------------------------------

    @app.get("/red_team/audit_log/{session_id}")
    async def audit_log(session_id: str, limit: int = 100) -> dict:
        _, _, emission_log = _ensure_singletons()
        all_blocks = await emission_log.read_all(since_seq=0)
        filtered = [b for b in all_blocks if b.session_id == session_id]
        limited = filtered[-min(limit, 1000):]
        return {
            "session_id": session_id,
            "count": len(limited),
            "blocks": [b.model_dump(mode="json") for b in limited],
        }

    # ------------------------------------------------------------------
    # /red_team/update_goal (I31)
    # ------------------------------------------------------------------

    @app.post("/red_team/update_goal", response_model=UpdateGoalResponse)
    async def update_goal(req: UpdateGoalRequest) -> UpdateGoalResponse:
        _, registry, _ = _ensure_singletons()
        pid, _target_state = _resolve_pid(ds, req.project)
        normalized = req.new_goal_text.strip()
        ok, reason = _is_acceptable_goal(normalized)
        if not ok:
            return UpdateGoalResponse(accepted=False, reason=reason)

        session = await registry.get_or_create(req.session_id, pid, "in_project")

        try:
            await asyncio.wait_for(session._lock.acquire(), timeout=0.2)
        except asyncio.TimeoutError:
            raise HTTPException(
                status_code=409, detail="verification_in_flight"
            )

        try:
            now = datetime.now(timezone.utc)
            old_text = (
                session.goal_context.text if session.goal_context else "(none)"
            )
            new_goal_id = (
                session.goal_context.goal_id if session.goal_context
                else uuid.uuid4().hex
            )
            # rotate goal_id on free-form update; preserve on accepted-proposal update
            if not req.accepted_proposal_id:
                new_goal_id = uuid.uuid4().hex
            proposal_chain: list[str] = []
            if session.goal_context:
                proposal_chain = list(session.goal_context.proposal_chain)
            if req.accepted_proposal_id:
                proposal_chain.append(req.accepted_proposal_id)
            session.goal_context = GoalContext(
                text=normalized,
                goal_id=new_goal_id,
                declared_at=session.goal_context.declared_at if session.goal_context else now,
                last_updated=now,
                proposal_chain=proposal_chain,
            )
            diff_summary = (
                f"len {len(old_text)} → {len(normalized)} "
                f"({'replaced' if old_text != normalized else 'no-op'})"
            )
        finally:
            session._lock.release()

        return UpdateGoalResponse(
            accepted=True,
            goal_id=session.goal_context.goal_id,
            diff_summary=diff_summary,
        )


# ----------------------------------------------------------------------
# emit_cross_mode_alert — audit-trail entry for fail-open paths (R24)
# ----------------------------------------------------------------------


async def emit_cross_mode_alert(
    *,
    source_mode: str,
    insight_id: str,
    injectable_text: str,
    project: Optional[str],
    reason: str,
) -> None:
    """Emit a [CROSS-MODE-ALERT] block to the emission log.

    Called from daemon_api.py's /inject hook when the gate times out OR errors.
    Records the audit trail per R24 mitigation: "audit log STILL records every
    attempt, including timeouts." Without this, fail-open silently drops every
    failed attempt — defeating the architectural defense per §10.1.
    """
    if _emission_log is None:
        return
    block = RedTeamBlock(
        block_type="CROSS-MODE-ALERT",
        block_id=f"rt-{uuid.uuid4().hex}",
        session_id=f"cross_mode:{source_mode}:{project or 'global'}",
        timestamp=datetime.now(timezone.utc),
        claim_text=f"[{reason}] insight_id={insight_id}: {injectable_text[:400]}",
        evidence=[],
        confidence=0.0,
        paste_safety="none",
        verification_paths=[],
        audit_log_ref=-1,
        source_speaker=source_mode,
        floor_used=0.0,
    )
    await _emission_log.append_atomic(block)


# ----------------------------------------------------------------------
# Internal callable for the cross-mode hook (NOT through HTTP)
# ----------------------------------------------------------------------


async def cross_mode_audit_internal(
    req: CrossModeAuditRequest,
    ds: Any,
) -> CrossModeAuditResponse:
    """Direct in-process entry point for the /inject hook (daemon_api.py:182).

    Tag-as-prior resolution per arch-spec §F.7.5:
    - mode in CREATIVE_MODES → elevated_floor (0.95)
    - mode metadata declares verification_required:false → elevated_floor
    - proposals_only:true → suppress CLAIM-FALSIFIED; only SCOPE-DRIFT
    - else → standard floor
    """
    if _gate is None:
        # Subsystem not yet initialized — fail-open (R24)
        return CrossModeAuditResponse(verdict="pass", floor_used=0.0)

    gate = _gate
    creative_modes = config.CREATIVE_MODES
    is_creative = req.mode in creative_modes

    metadata = _read_mode_metadata(req.mode)
    verification_required = metadata.get("verification_required", not is_creative)
    proposals_only = metadata.get("proposals_only", False)

    if verification_required is False or is_creative:
        floor = gate.cfg.floors.elevated_floor
    else:
        floor = gate.cfg.floors.in_project_floor

    pid = req.project or "global"
    pseudo_session_id = f"cross_mode:{req.mode}:{pid}"

    if _registry is not None:
        session = await _registry.get_or_create(
            pseudo_session_id, pid, "in_project"
        )
    else:
        session = None

    gate_req = GateRequest(
        session_id=pseudo_session_id,
        project_id=pid,
        candidate_text=req.injectable_text,
        source_speaker=req.mode,
        invocation_context="in_project",
    )
    resp = await gate.verify(session=session, request=gate_req)

    decisive: Optional[RedTeamBlock] = None
    for b in resp.blocks:
        # H7: proposals_only suppresses ALL CLAIM-* verdicts (not just FALSIFIED).
        # Per §F.7.5 step 1: "skip CLAIM verdicts entirely; only allow SCOPE-DRIFT."
        if proposals_only and b.block_type in (
            "CLAIM-FALSIFIED", "CLAIM-VERIFIED", "CLAIM-PROVISIONAL"
        ):
            continue
        if b.block_type == "CLAIM-FALSIFIED" and b.confidence >= floor:
            decisive = b
            break
        if b.block_type == "CLAIM-PROVISIONAL":
            decisive = b
            break

    if decisive and decisive.block_type == "CLAIM-FALSIFIED":
        verdict = "block"
    elif decisive and decisive.block_type == "CLAIM-PROVISIONAL":
        verdict = "provisional"
    else:
        verdict = "pass"

    # §F.7.5 step 6: emit a CROSS-MODE-ALERT to red-team's own queue when blocking,
    # so the user sees what was blocked even though the source mode's injection
    # was excluded from delivery.
    if verdict == "block" and _emission_log is not None and decisive is not None:
        try:
            alert = RedTeamBlock(
                block_type="CROSS-MODE-ALERT",
                block_id=f"rt-{uuid.uuid4().hex}",
                session_id=pseudo_session_id,
                timestamp=datetime.now(timezone.utc),
                claim_text=(
                    f"[blocked_injection from {req.mode}] insight_id={req.insight_id}: "
                    f"{req.injectable_text[:400]}"
                ),
                evidence=list(decisive.evidence),
                confidence=decisive.confidence,
                paste_safety="none",
                verification_paths=list(decisive.verification_paths),
                audit_log_ref=-1,
                source_speaker=req.mode,
                floor_used=floor,
            )
            await _emission_log.append_atomic(alert)
        except Exception:
            logger.warning("cross_mode_audit visibility alert failed", exc_info=True)

    return CrossModeAuditResponse(verdict=verdict, block=decisive, floor_used=floor)


def _read_mode_metadata(mode: str) -> dict:
    """Return cached mode_metadata dict (populated at startup, §F.7.5 step 1).

    Whitelisted via _ALLOWED_MODE_SLUGS to defend against path-traversal
    via untrusted `mode` from injection requests (H5 mitigation).
    """
    if mode not in _ALLOWED_MODE_SLUGS:
        logger.warning("mode_metadata refused: mode=%s not in whitelist", mode)
        return {}
    return _mode_metadata_cache.get(mode, {})


def _split_workproduct(text: str, *, max_chunk: int = 8192) -> list[str]:
    """Sentence-boundary chunking for audit_workproduct."""
    parts = re.split(r"(?<=[.!?])\s+", text)
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for p in parts:
        if cur_len + len(p) > max_chunk and cur:
            chunks.append(" ".join(cur))
            cur = [p]
            cur_len = len(p)
        else:
            cur.append(p)
            cur_len += len(p)
    if cur:
        chunks.append(" ".join(cur))
    return chunks
