"""Daemon hook handlers -- user_prompt, pre_tool, post_tool, stop.

These are the hot path: called on every Claude Code tool invocation.
Each handler receives DaemonState and registers routes on the app.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import fcntl
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI

import config
from daemon_state import DaemonState
from heuristics import analyze_prompt, analyze_stuck_pattern
from meta_grpo import MetaGRPO, extract_injection_category
from daemon_injection import select_and_deliver
from models import (
    Interaction, SentinelEvent,
    UserPromptRequest, PreToolRequest, PostToolRequest, StopRequest, HookResponse,
)
from scoring import is_mode_terminal, score_previous_interaction

logger = logging.getLogger("sentinel")


_EVENT_LOG_MAX_LINES = 5000  # SC1: Rotate event_log.jsonl to prevent unbounded growth


def _count_newlines_fast(path: Path) -> int:
    count = 0
    with path.open("rb") as f:
        while chunk := f.read(65536):
            count += chunk.count(b"\n")
    return count


def _load_research_metrics(state, pid: str) -> dict | None:
    """R6: Load research quality metrics for cold-start GRPO bypass.

    Reads from .research/corpus_index.json and .research/knowledge_graph.json
    in the project directory. Returns None if not a research project.
    """
    import json as _json
    registry = config.load_registry()
    project_path = None
    for path in registry:
        if config.project_id(path) == pid:
            project_path = path
            break
    if not project_path:
        return None

    corpus_index = Path(project_path) / ".research" / "corpus_index.json"
    kg_path = Path(project_path) / ".research" / "knowledge_graph.json"
    gap_tracker = Path(project_path) / ".research" / "gap_tracker.json"

    if not corpus_index.exists():
        return None  # Not a research project

    files: list[dict] = []
    avg_words = 0.0
    try:
        index = _json.loads(corpus_index.read_text())
        files = index.get("files", [])
        word_counts = [f.get("word_count", 0) for f in files]
        avg_words = sum(word_counts) / max(len(word_counts), 1)
    except Exception:
        pass

    avg_sources = 0.0
    try:
        src_total = 0
        for f in files:
            fpath = Path(project_path) / f["path"]
            if not fpath.exists():
                continue
            content = fpath.read_text()
            in_sources = False
            for line in content.split("\n"):
                if "## Sources" in line or "## References" in line:
                    in_sources = True
                    continue
                if in_sources and line.startswith("|") and not line.startswith("| #") and not line.startswith("|---"):
                    src_total += 1
                if in_sources and line.startswith("## ") and "Sources" not in line:
                    break
        avg_sources = src_total / max(len(files), 1)
    except Exception:
        pass

    graph_density = 0.0
    try:
        if kg_path.exists():
            kg = _json.loads(kg_path.read_text())
            nodes = len(kg.get("nodes", []))
            edges = len(kg.get("edges", []))
            graph_density = edges / max(nodes, 1)
    except Exception:
        pass

    gap_completion = 0.0
    try:
        if gap_tracker.exists():
            gaps = _json.loads(gap_tracker.read_text())
            completed = sum(1 for g in gaps if g.get("documents_produced", 0) > 0)
            gap_completion = completed / max(len(gaps), 1)
    except Exception:
        pass

    return {
        "avg_word_count": avg_words,
        "avg_source_count": avg_sources,
        "avg_cross_ref_count": 0.0,  # Computed from xref index if available
        "gap_completion_rate": gap_completion,
        "citation_graph_density": graph_density,
    }

def log_event(log_path: Path, event_type: str, data: dict) -> None:
    """Append a structured event to a project's event log."""
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "type": event_type,
        **data,
    }
    lock_path = log_path.with_suffix(log_path.suffix + ".lock")
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            with log_path.open("a") as f:
                f.write(json.dumps(entry) + "\n")
            if _count_newlines_fast(log_path) <= _EVENT_LOG_MAX_LINES:
                return
            lines = log_path.read_text().splitlines()
            tmp = log_path.with_suffix(log_path.suffix + ".tmp")
            with tmp.open("w") as f:
                f.write("\n".join(lines[-4000:]) + "\n")
            os.replace(tmp, log_path)
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        logger.warning("failed to append/rotate event log %s: %s", log_path, exc)


def register_hook_routes(app: FastAPI, ds: DaemonState) -> None:
    """Register all /hook/* routes on the app."""

    @app.post("/hook/user_prompt", response_model=HookResponse)
    async def hook_user_prompt(req: UserPromptRequest) -> HookResponse:
        from_mode = is_mode_terminal(req.cwd)
        state, grpo, interactions, pid, is_project = ds.resolve_project(req.cwd)
        event_log = state.state_dir / "event_log.jsonl"

        event = SentinelEvent(
            event_type="user_prompt",
            session_id=req.session_id,
            payload={"prompt": req.prompt, "cwd": req.cwd, "from_mode": from_mode, "project": pid},
        )
        state.route_event(event)

        if not from_mode:
            state.update_context(event)
            state.update_signal(
                session_id=req.session_id,
                working_dir=req.cwd,
                turn_count=state._turn_count,
            )

        sid = req.session_id
        log_event(event_log, "user_prompt", {
            "turn": state._turn_count,
            "prompt_length": len(req.prompt),
            "prompt_preview": req.prompt[:100],
            "session_id": sid,
            "project": pid,
            "from_mode": from_mode,
        })

        # Stream 2: Forward full prompt to Braintrust
        if not from_mode:
            await ds.braintrust.forward_prompt(
                req.prompt, turn=state._turn_count,
                session_id=sid, project_id=pid,
            )

        # Per-project scoring and interaction tracking
        if not from_mode:
            if sid not in interactions:
                interactions[sid] = []
            sess = interactions[sid]

            # Collect tools used by previous turn from state context
            current_ts = datetime.now(timezone.utc).isoformat()
            if sess:
                previous = sess[-1]
                # Populate tools_used from state context (tools recorded since last prompt)
                ctx = state.read_context()
                recent_tools = ctx.get("recent_tools", [])
                previous.tools_used = [
                    t["tool"] for t in recent_tools
                    if t.get("turn") == previous.turn
                ]

                score_previous_interaction(previous, req.prompt, current_ts=current_ts)
                log_event(event_log, "scoring", {
                    "session_id": sid,
                    "project": pid,
                    "scored_turn": previous.turn,
                    "user_correction": previous.user_correction,
                    "task_completed": previous.task_completed,
                    "response_quality": previous.response_quality,
                    "insights_adopted": previous.insights_adopted,
                    "insights_dismissed": previous.insights_dismissed,
                })

                # Stream 4: Forward scoring signals to Braintrust (Loop 4 closure)
                await ds.braintrust.forward_scoring(
                    turn=previous.turn,
                    response_quality=previous.response_quality or 0.5,
                    user_correction=previous.user_correction,
                    task_completed=previous.task_completed,
                    adopted=previous.insights_adopted,
                    dismissed=previous.insights_dismissed,
                    session_id=sid, project_id=pid,
                )

                # Outcome tracking: mark adopted turns for delayed quality comparison (obs6)
                if previous.insights_adopted:
                    recent_scores = [
                        i.response_quality for i in interactions.get(sid, [])[-4:-1]
                        if i.response_quality is not None
                    ]
                    baseline = sum(recent_scores) / len(recent_scores) if recent_scores else 0.5
                    # Per-mode outcome look-ahead: creative modes get longer windows
                    adopted_modes = [a.get("mode", "") for a in previous.insights_adopted]
                    lookahead = max(
                        config.OUTCOME_LOOKAHEAD_PER_MODE.get(m, config.OUTCOME_LOOKAHEAD_DEFAULT)
                        for m in adopted_modes
                    ) if adopted_modes else config.OUTCOME_LOOKAHEAD_DEFAULT
                    previous.outcome_tracking = {
                        "baseline_quality": round(baseline, 4),
                        "check_at_turn": state._turn_count + lookahead,
                        "adopted_modes": adopted_modes,
                    }

                # Check pending outcome measurements from earlier turns
                max_lookahead = max(config.OUTCOME_LOOKAHEAD_PER_MODE.values(), default=3)
                for earlier in interactions.get(sid, [])[-(max_lookahead + 4):-(config.OUTCOME_LOOKAHEAD_DEFAULT)]:
                    if (earlier.outcome_tracking
                            and earlier.outcome_delta is None
                            and state._turn_count >= earlier.outcome_tracking.get("check_at_turn", 999)):
                        recent_quals = [
                            i.response_quality for i in interactions.get(sid, [])[-3:]
                            if i.response_quality is not None
                        ]
                        if recent_quals:
                            current_mean = sum(recent_quals) / len(recent_quals)
                            earlier.outcome_delta = round(
                                current_mean - earlier.outcome_tracking["baseline_quality"], 4
                            )
                            log_event(event_log, "outcome_measured", {
                                "source_turn": earlier.turn,
                                "baseline": earlier.outcome_tracking["baseline_quality"],
                                "outcome": round(current_mean, 4),
                                "delta": earlier.outcome_delta,
                                "adopted_modes": earlier.outcome_tracking["adopted_modes"],
                                "project": pid,
                            })

                # Persist scoring history (Phase 0.1 Build 4)
                state.append_scoring_history({
                    "turn": previous.turn,
                    "session_id": sid,
                    "response_quality": previous.response_quality,
                    "user_correction": previous.user_correction,
                    "task_completed": previous.task_completed,
                    "tools_used": previous.tools_used,
                    "adopted": previous.insights_adopted,
                    "dismissed": previous.insights_dismissed,
                    "ts": current_ts,
                })

                # Neural scorer training data collection (Level 7)
                if previous.insights_adopted or previous.insights_dismissed:
                    try:
                        from neural_training_pipeline import NeuralTrainingPipeline
                        pipeline = NeuralTrainingPipeline(state_dir=state.state_dir)
                        for a in previous.insights_adopted:
                            pipeline.record_training_example(
                                injection_text=a.get("text", ""),
                                mode=a.get("mode", ""),
                                category=extract_injection_category(a.get("text", ""), state.load_sos(a.get("mode", "prompt_forge")).weights) or "",
                                context_prompt=previous.user_prompt,
                                adopted=True,
                                response_quality=previous.response_quality or 0.5,
                                explicit=a.get("explicit", False),
                            )
                        for d in previous.insights_dismissed:
                            pipeline.record_training_example(
                                injection_text=d.get("text", ""),
                                mode=d.get("mode", ""),
                                category=extract_injection_category(d.get("text", ""), state.load_sos(d.get("mode", "prompt_forge")).weights) or "",
                                context_prompt=previous.user_prompt,
                                adopted=False,
                                response_quality=previous.response_quality or 0.5,
                                explicit=d.get("explicit", False),
                            )
                    except Exception:
                        pass  # training data collection is best-effort

            sess.append(Interaction(
                turn=state._turn_count,
                user_prompt=req.prompt,
                turn_ts=current_ts,
            ))

        # Per-project GRPO trigger (learning mode: faster cycle)
        _learn_grpo_cfg = state.state_dir / "learning" / "config.json"
        _is_learn_grpo = _learn_grpo_cfg.exists()
        _grpo_trigger = config.LEARN_MODE_GRPO_TRIGGER_TURNS if _is_learn_grpo else config.GRPO_TRIGGER_TURNS
        if state._turn_count > 0 and state._turn_count % _grpo_trigger == 0:
            # Fix 1C: Per-session scoring — weight recent sessions higher,
            # prevent cross-session dilution that causes evaluator crashes.
            session_lists = [s for s in interactions.values() if s]
            if session_lists:
                # Sort by recency (most recent interaction timestamp)
                session_lists.sort(key=lambda s: s[-1].turn_ts if s and s[-1].turn_ts else "", reverse=True)
                # Weighted merge: most recent session gets 2x representation
                all_ints: list = []
                for idx, sess in enumerate(session_lists):
                    weight = 2 if idx == 0 else 1
                    all_ints.extend(sess * weight)
            else:
                all_ints = []
            # Learning mode: tighter rolling window for faster GRPO adaptation
            if _is_learn_grpo and len(all_ints) > config.LEARN_MODE_GRPO_ROLLING_WINDOW:
                all_ints = all_ints[-config.LEARN_MODE_GRPO_ROLLING_WINDOW:]
            # R6: Research cold-start bypass — use document quality heuristics
            # when interaction count is below meaningful threshold
            research_metrics = None
            if len(all_ints) < config.RESEARCH_COLD_START_THRESHOLD:
                try:
                    research_metrics = _load_research_metrics(state, pid)
                except Exception:
                    pass

            log_event(event_log, "grpo_trigger", {
                "turn": state._turn_count,
                "interactions": len(all_ints),
                "project": pid,
                "research_cold_start": research_metrics is not None,
            })
            for mode in config.MODES:
                before = state.load_sos(mode)
                if research_metrics and len(all_ints) < config.RESEARCH_COLD_START_THRESHOLD:
                    # Cold-start: inject synthetic interactions from research metrics
                    synthetic = Interaction(
                        turn=state._turn_count,
                        user_prompt="[RESEARCH QUALITY SIGNAL]",
                        turn_ts=datetime.now(timezone.utc).isoformat(),
                        source_system="autonomous",
                        response_quality=grpo._research_heuristic_score(
                            mode, state.load_sos(mode).weights, research_metrics),
                        task_completed=research_metrics["gap_completion_rate"] > 0.3,
                    )
                    augmented = all_ints + [synthetic] * 3  # 3x weight for research signal
                    await grpo.tune_async(mode, augmented,
                                          blend_override=config.LEARN_MODE_GRPO_BLEND_RATIO if _is_learn_grpo else None,
                                          sigma_override=config.LEARN_MODE_GRPO_SIGMA_ACCUMULATE if _is_learn_grpo else None)
                else:
                    await grpo.tune_async(mode, all_ints,
                                          blend_override=config.LEARN_MODE_GRPO_BLEND_RATIO if _is_learn_grpo else None,
                                          sigma_override=config.LEARN_MODE_GRPO_SIGMA_ACCUMULATE if _is_learn_grpo else None)
                after = state.load_sos(mode)
                evaluator_val = after.orbit[-1] if after.orbit else 0.0
                changed = before.weights != after.weights
                log_event(event_log, "grpo_result", {
                    "mode": mode,
                    "project": pid,
                    "iteration": after.iteration,
                    "evaluator": evaluator_val,
                    "convergence_gap": after.convergence_gap,
                    "weights_changed": changed,
                })
                # Stream 3: Forward GRPO data to Braintrust
                await ds.braintrust.forward_grpo(
                    mode=mode, weights=after.weights, evaluator=evaluator_val,
                    convergence_gap=after.convergence_gap, weights_changed=changed,
                    iteration=after.iteration, session_id=sid, project_id=pid,
                )
            # Meta-GRPO: tune cross-mode priorities after per-mode GRPO
            meta = MetaGRPO(state_manager=state)
            # Dual-track meta_stats with origin credit + genealogy ROI (Pillar 2)
            meta_stats: dict[str, dict] = {}
            for mode in config.MODES:
                sos = state.load_sos(mode)
                meta_stats[mode] = {
                    "adopted": 0.0, "dismissed": 0.0, "origin_credit": 0.0,
                    "convergence_gap": sos.convergence_gap,
                    "diversity_index": getattr(sos, 'diversity_index', 0.5),
                    "deliveries": 0,
                    "offspring_roi": 0.0,
                }

            for i in all_ints:
                for a in i.insights_adopted:
                    dm = a.get("mode", "")
                    om = a.get("origin_mode", "")
                    if dm in meta_stats:
                        if om and om != dm and om in meta_stats:
                            meta_stats[dm]["adopted"] += 0.6  # Delivery: 60%
                            meta_stats[om]["origin_credit"] += 0.4  # Origin: 40%
                        else:
                            meta_stats[dm]["adopted"] += 1.0
                for d in i.insights_dismissed:
                    dm = d.get("mode", "")
                    om = d.get("origin_mode", "")
                    if dm in meta_stats:
                        if om and om != dm and om in meta_stats:
                            meta_stats[dm]["dismissed"] += 0.8
                            meta_stats[om]["dismissed"] += 0.2
                        else:
                            meta_stats[dm]["dismissed"] += 1.0

            # Count deliveries per mode from persisted file (survives daemon restarts)
            try:
                for mode in config.MODES:
                    persisted = state.read_injection_deliveries(n=50, mode=mode)
                    meta_stats[mode]["deliveries"] = len(persisted)
            except Exception:
                # Fallback to in-memory if persisted read fails
                for i in all_ints:
                    for inj in i.injections_delivered:
                        m = inj.get("mode", "")
                        if m in meta_stats:
                            meta_stats[m]["deliveries"] += 1
            for mode in config.MODES:
                meta_stats[mode]["adopted"] += meta_stats[mode]["origin_credit"]

            # Genealogy ROI for ALL modes (not just creative — AS has 41x ROI)
            try:
                from state_metrics import compute_genealogy_roi
                genealogy = compute_genealogy_roi(state)
                for mode in config.MODES:
                    roi_data = genealogy.get(mode, {})
                    meta_stats[mode]["offspring_roi"] = roi_data.get("roi", 0.0)
                    meta_stats[mode]["offspring_count"] = roi_data.get("offspring_count", 0)
            except Exception:
                pass  # Genealogy is best-effort

            meta_weights = meta.tune(meta_stats)
            log_event(event_log, "meta_grpo_result", {
                "project": pid,
                "meta_weights": meta_weights,
            })

            # --- Futures Market: prediction market alongside meta-GRPO ---
            if getattr(config, "FUTURES_MARKET_ENABLED", True):
                try:
                    from futures_market import FuturesMarket
                    market = FuturesMarket(state.state_dir)
                    winners = market.clear_market()
                    if winners:
                        for mode in config.MODES:
                            rep = market.get_reputation(mode)
                            if rep and rep.reputation > 0.0:
                                current = meta_weights.get(mode, 0.1)
                                meta_weights[mode] = 0.7 * current + 0.3 * rep.reputation
                        total = sum(meta_weights.values()) or 1.0
                        meta_weights = {m: w / total for m, w in meta_weights.items()}
                    log_event(event_log, "futures_market_cleared", {
                        "winners": len(winners),
                        "project": pid,
                    })
                except Exception:
                    logger.debug("futures_market cycle failed", exc_info=True)

            # Pillar 1A: Dormancy detection + annealing
            from grpo import detect_dormancy, anneal_mode
            for mode in config.MODES:
                sos = state.load_sos(mode)
                if detect_dormancy(sos):
                    if sos.last_anneal_iteration == 0 or sos.iteration - sos.last_anneal_iteration >= config.DORMANCY_COOLDOWN:
                        result = anneal_mode(state, mode)
                        log_event(event_log, "mode_annealed", {**result, "project": pid})

            # Pillar 1A: Meta-weight boost for recently-annealed modes
            for mode in config.MODES:
                sos = state.load_sos(mode)
                if sos.last_anneal_iteration > 0 and sos.iteration - sos.last_anneal_iteration < config.DORMANCY_BOOST_DURATION:
                    meta_stats[mode]["adopted"] *= 2.0

            # Gap 4: CEGL cycle trigger — every CEGL_TRIGGER_EVERY_N_GRPO iterations
            try:
                first_sos = state.load_sos(config.MODES[0])
                if first_sos.iteration > 0 and first_sos.iteration % config.CEGL_TRIGGER_EVERY_N_GRPO == 0:
                    from cegl_cycle import CEGLCycle
                    cegl = CEGLCycle(project=pid)
                    cegl_result = cegl.run(trigger="scheduled")
                    log_event(event_log, "cegl_cycle", {
                        "project": pid,
                        "pillars": cegl_result.pillars_executed,
                        "duration_ms": round(cegl_result.total_duration_ms, 1),
                    })
            except Exception:
                logger.debug("CEGL cycle trigger failed", exc_info=True)

            # --- Perturbation Engine: probe if stuck in accumulation ---
            if getattr(config, "PERTURBATION_ENGINE_ENABLED", True):
                try:
                    from perturbation_engine import PerturbationEngine, ConvergenceSnapshot
                    pte = PerturbationEngine(state.state_dir)
                    first_sos = state.load_sos(config.MODES[0])
                    prev_orbit = first_sos.orbit[-2] if len(first_sos.orbit) >= 2 else 0.0
                    snapshot = ConvergenceSnapshot(
                        iteration=first_sos.iteration,
                        convergence_gap=first_sos.convergence_gap,
                        gap_delta=first_sos.convergence_gap - prev_orbit,
                        orbit_value=first_sos.orbit[-1] if first_sos.orbit else 0.0,
                        phase=getattr(first_sos, "phase", ""),
                    )
                    pte.ingest(snapshot)
                    condition = pte.detect_condition()
                    if condition.value != "healthy":
                        probe = pte.propose_probe(condition)
                        if probe:
                            log_event(event_log, "perturbation_proposed", {
                                "condition": condition.value,
                                "probe_type": probe.probe_type.value,
                                "iteration": first_sos.iteration,
                                "project": pid,
                            })
                except Exception:
                    logger.debug("perturbation_engine cycle failed", exc_info=True)

            # --- Morphism Detector: batch scan every 10 GRPO cycles ---
            if getattr(config, "MORPHISM_DETECTOR_ENABLED", True):
                try:
                    first_sos = state.load_sos(config.MODES[0])
                    if first_sos.iteration > 0 and first_sos.iteration % 10 == 0:
                        from morphism_detector import MorphismDetector
                        from tactic_profiler import TacticProfiler
                        detector = MorphismDetector(state.state_dir)
                        profiler = TacticProfiler(state.state_dir)
                        profiles = profiler.get_all_profiles()
                        if len(profiles) >= 2:
                            candidates = detector.detect_candidates(profiles)
                            for candidate in candidates[:5]:
                                detector.validate_morphism(candidate)
                            log_event(event_log, "morphism_scan", {
                                "profiles_scanned": len(profiles),
                                "candidates_found": len(candidates),
                                "project": pid,
                            })
                except Exception:
                    logger.debug("morphism_detector batch failed", exc_info=True)

            # --- Mode Evolution: periodic health report + prompt adaptation ---
            if getattr(config, "MODE_EVOLUTION_ENABLED", False):
                try:
                    first_sos = state.load_sos(config.MODES[0])
                    if first_sos.iteration > 0 and first_sos.iteration % getattr(config, "MODE_EVOLUTION_REPORT_INTERVAL", 100) == 0:
                        from mode_evolution import ModeHealthReport, compute_evolution_action
                        for mode in config.MODES:
                            sos = state.load_sos(mode)
                            deliveries = max(meta_stats.get(mode, {}).get("deliveries", 1), 1)
                            adoption_rate = meta_stats.get(mode, {}).get("adopted", 0) / deliveries
                            report = ModeHealthReport(
                                mode=mode,
                                iteration_range=(max(0, first_sos.iteration - 100), first_sos.iteration),
                                adoption_rate=adoption_rate,
                                total_injections=int(deliveries),
                                meta_learner_consult_rate=meta_weights.get(mode, 0.1),
                            )
                            action = compute_evolution_action(report)
                            if action.value in ("redesign", "amplify"):
                                log_event(event_log, "mode_evolution_triggered", {
                                    "mode": mode,
                                    "action": action.value,
                                    "adoption_rate": round(adoption_rate, 3),
                                    "iteration": first_sos.iteration,
                                })
                except Exception:
                    logger.debug("mode_evolution cycle failed", exc_info=True)

            # Rolling window trim moved AFTER injection delivery (Fix B)
            # to preserve attribution data for the current turn

        # --- Hedged Engine: parallel fan-out observation (shadow mode) ---
        if getattr(config, "HEDGED_ENGINE_ENABLED", False) and not from_mode:
            try:
                from hedged_engine import HedgedAnalysisEngine
                hedged = HedgedAnalysisEngine(state.state_dir)
                dispatch = hedged.fan_out(event, active_modes=config.MODES)
                log_event(event_log, "hedged_dispatch", {
                    "dispatch_id": dispatch.dispatch_id,
                    "mode_targets": dispatch.mode_targets,
                    "turn": state._turn_count,
                })
            except Exception:
                logger.debug("hedged_engine observation failed", exc_info=True)

        # Auto-injection analysis
        ctx = state.read_context()
        auto = analyze_prompt(
            prompt=req.prompt,
            recent_files=ctx.get("files_touched", []),
            strategy_weights=state.load_sos("prompt_forge").weights,
        )

        # Idea Reactor: stuck pattern detection
        stuck = None
        if not from_mode and sid in interactions and interactions[sid]:
            stuck = analyze_stuck_pattern(interactions[sid])

        # --- Idea Amplification Pipeline: transform primitive ideas into specs ---
        if getattr(config, "IDEA_PIPELINE_ENABLED", False) and not from_mode:
            try:
                from idea_pipeline import IdeaAmplificationPipeline
                pipeline = IdeaAmplificationPipeline(state.state_dir)
                amplified = pipeline.run(
                    raw_text=req.prompt,
                    session_id=sid,
                    turn=state._turn_count,
                )
                if amplified and amplified.spec:
                    from models import Insight
                    spec_insight = Insight(
                        insight_id=f"idea-amp-{state._turn_count}",
                        mode="idea_reactor",
                        injectable_text=amplified.format_injection(),
                        confidence=amplified.confidence,
                        status="approved",
                    )
                    state.queue_injection(spec_insight)
                    log_event(event_log, "idea_amplified", {
                        "intent": amplified.intent_type.value if hasattr(amplified.intent_type, 'value') else str(amplified.intent_type),
                        "stages_run": amplified.stages_completed,
                        "latency_ms": amplified.total_latency_ms,
                    })
            except Exception:
                logger.debug("idea_pipeline failed", exc_info=True)

        # --- Learning Mode: Trigger touches + spaced repetition + @mode ---
        learn_config_path = state.state_dir / "learning" / "config.json"
        if learn_config_path.exists() and not from_mode:
            # Touch trigger files to wake mode panes instantly
            for tmode in ["arch_sentinel", "idea_reactor", "orange_team"]:
                trigger = state.state_dir / "modes" / tmode / "trigger"
                trigger.parent.mkdir(parents=True, exist_ok=True)
                trigger.touch()

            # Spaced repetition: check for due review concepts
            try:
                from learning_profile import get_review_due, increment_turn
                current_turn = increment_turn(state.state_dir)
                due_concepts = get_review_due(state.state_dir, current_turn)
                if due_concepts:
                    concept = due_concepts[0]
                    from models import Insight
                    # [M3] status="approved" bypasses normal "pending" gating in select_and_deliver.
                    # Insight model accepts any str for status (models.py:35).
                    review_insight = Insight(
                        insight_id=f"sr-review-{concept.get('name', 'unknown')}-{current_turn}",
                        mode="orange_team",
                        injectable_text=(
                            f"[SENTINEL:ORANGE_TEAM] REVIEW: Quick recall check — "
                            f"you covered '{concept.get('name', '')}' earlier "
                            f"(confidence: {concept.get('confidence', 0):.0%}). "
                            f"Can you explain it without looking? "
                            f"What's the key thing Patrick would care about?"
                        ),
                        confidence=0.95,
                        status="approved",
                    )
                    state.queue_injection(review_insight)
            except Exception:
                pass

            # @mode direct addressing
            prompt_text = req.prompt.strip()
            for prefix, dmode in [("@AS", "arch_sentinel"), ("@OT", "orange_team"), ("@IR", "idea_reactor"),
                                  ("@as", "arch_sentinel"), ("@ot", "orange_team"), ("@ir", "idea_reactor")]:
                if prompt_text.startswith(prefix):
                    from models import Insight
                    direct_insight = Insight(
                        insight_id=f"direct-{dmode}-{state._turn_count}",
                        mode=dmode,
                        injectable_text=(
                            f"[DIRECT ADDRESS] The learner is specifically asking for your perspective: "
                            f"{prompt_text}"
                        ),
                        confidence=0.99,
                        status="approved",
                    )
                    state.queue_injection(direct_insight)
                    break

        # Injection selection, ranking, filtering, and delivery
        _selected, additional = select_and_deliver(
            state=state,
            interactions=interactions,
            sid=sid,
            pid=pid,
            prompt=req.prompt,
            auto_result=auto,
            stuck_result=stuck,
            event_log=event_log,
            from_mode=from_mode,
            log_event_fn=log_event,
        )

        # Rolling window: trim old interactions AFTER injection delivery
        # so adoption/dismissal signals are preserved (Fix A + B)
        ROLLING_WINDOW = 60
        for s in interactions.values():
            if len(s) > ROLLING_WINDOW:
                del s[:len(s) - ROLLING_WINDOW]

        # Reconcile implemented injections (stale-by-content, not just stale-by-time)
        reconciled = state.reconcile_implemented_injections()
        if reconciled > 0:
            log_event(event_log, "injections_reconciled", {
                "count": reconciled,
                "turn": state._turn_count,
                "project": pid,
            })

        return HookResponse(additionalContext=additional)

    @app.post("/hook/pre_tool")
    async def hook_pre_tool(req: PreToolRequest) -> dict:
        state = ds.resolve_project(req.cwd)[0]
        event = SentinelEvent(
            event_type="pre_tool",
            session_id=req.session_id,
            payload={"tool_name": req.tool_name, "tool_input": req.tool_input},
        )
        state.route_event(event)

        # Mode terminals also receive cognitive interventions for their own
        # tool calls (oracle, tripwire, preheater). Other from_mode checks in
        # post_tool still gate working-session-only logic (causal chains, etc).

        # Priority 0: Compaction Bridge -- reinject verified facts after context reset
        if getattr(config, "COMPACTION_BRIDGE_ENABLED", True):
            try:
                from compaction_bridge import get_bridge as get_compaction_bridge
                bridge = get_compaction_bridge()
                if bridge.has_pending_reinject(req.session_id):
                    from verification_oracle import get_cache
                    cache = get_cache(state.state_dir, req.session_id)
                    context = bridge.generate_reinject_context(cache._data)
                    bridge.clear_pending(req.session_id)
                    if context:
                        return {"additionalContext": context}
            except Exception:
                logger.debug("compaction_bridge pre_tool failed", exc_info=True)

        # Priority 1: Thinking Tripwire -- most urgent (agent was struggling)
        if config.THINKING_TRIPWIRE_ENABLED:
            try:
                from thinking_tripwire import drain_for_pre_tool
                tripwire_msg = drain_for_pre_tool(
                    state_dir=state.state_dir,
                    current_turn=state._turn_count,
                )
                if tripwire_msg:
                    return {"additionalContext": tripwire_msg}
            except Exception:
                logger.debug("thinking_tripwire drain failed", exc_info=True)

        # Priority 2: Verification Oracle -- prevents redundant work
        if config.VERIFICATION_ORACLE_ENABLED and req.tool_name in ("Read", "Grep", "Glob"):
            try:
                from verification_oracle import on_pre_tool as oracle_check
                hint = oracle_check(
                    state_dir=state.state_dir,
                    session_id=req.session_id,
                    turn=state._turn_count,
                    tool_name=req.tool_name,
                    tool_input=req.tool_input,
                )
                if hint:
                    return {"additionalContext": hint}
            except Exception:
                logger.debug("verification_oracle pre_tool failed", exc_info=True)

        # Priority 3: Search Preheater -- improves search efficiency
        if config.SEARCH_PREHEATER_ENABLED and req.tool_name in ("Glob", "Grep", "Read"):
            try:
                from search_preheater import on_pre_tool as preheater_check
                hint = preheater_check(
                    state_dir=state.state_dir,
                    tool_name=req.tool_name,
                    tool_input=req.tool_input,
                )
                if hint:
                    return {"additionalContext": hint}
            except Exception:
                logger.debug("search_preheater pre_tool failed", exc_info=True)

        # Priority 4: Knowledge Bridge -- surface relevant asymmetries at breakpoints
        if getattr(config, "KNOWLEDGE_BRIDGE_ENABLED", True) and not is_mode_terminal(req.cwd):
            try:
                from knowledge_bridge import KnowledgeAsymmetryBridge
                bridge = KnowledgeAsymmetryBridge(state.state_dir)
                hint = bridge.check_asymmetry(
                    user_action=req.tool_name,
                    tool_input=req.tool_input,
                    turn=state._turn_count,
                    session_id=req.session_id,
                )
                if hint:
                    return {"additionalContext": hint}
            except Exception:
                logger.debug("knowledge_bridge pre_tool failed", exc_info=True)

        # Priority 5: Skill Evolution -- select variant for tracked skill invocations
        if getattr(config, "SKILL_EVOLUTION_ENABLED", True) and req.tool_name == "Skill":
            try:
                from skill_evolution import SkillEvolutionEngine
                evo = SkillEvolutionEngine(state.state_dir)
                skill_name = req.tool_input.get("skill", "")
                if skill_name and evo.is_tracked(skill_name):
                    variant = evo.select_variant(skill_name)
                    if variant and variant.variant_id > 0:
                        log_event(state.state_dir / "event_log.jsonl", "skill_variant_selected", {
                            "skill": skill_name,
                            "variant_id": variant.variant_id,
                            "weight": round(variant.weight, 3),
                            "turn": state._turn_count,
                        })
                        return {"additionalContext": f"[SKILL VARIANT {variant.variant_id}] {variant.content[:500]}"}
            except Exception:
                logger.debug("skill_evolution pre_tool failed", exc_info=True)

        return {}

    @app.post("/hook/post_tool")
    async def hook_post_tool(req: PostToolRequest) -> dict:
        from_mode = is_mode_terminal(req.cwd)
        state, _grpo, _interactions, pid, _is_project = ds.resolve_project(req.cwd)
        event_log = state.state_dir / "event_log.jsonl"
        file_path = req.tool_input.get("file_path", "")

        # R3: Reject out-of-scope file paths before any file reads
        if file_path and not ds.is_path_in_project(file_path):
            log_event(event_log, "file_path_rejected", {
                "file_path": file_path,
                "tool_name": req.tool_name,
                "reason": "not within any registered project",
            })
            file_path = ""

        # Generate tool output summary when upstream provides none (P0 fix)
        summary = req.tool_output_summary
        if not summary:
            if req.tool_name == "Read":
                summary = f"Read {file_path} offset={req.tool_input.get('offset', 0)} limit={req.tool_input.get('limit', 'full')}"
            elif req.tool_name == "Grep":
                summary = f"Grep pattern={req.tool_input.get('pattern', '')[:80]} path={req.tool_input.get('path', '')[:60]}"
            elif req.tool_name == "Bash":
                summary = f"Bash cmd={req.tool_input.get('command', '')[:150]}"
            elif req.tool_name in ("Edit", "Write"):
                summary = f"{req.tool_name} {file_path}"
            elif req.tool_name == "Glob":
                summary = f"Glob pattern={req.tool_input.get('pattern', '')[:80]}"

        event = SentinelEvent(
            event_type="post_tool",
            session_id=req.session_id,
            payload={
                "tool_name": req.tool_name,
                "file": file_path,
                "tool_output_summary": summary,
            },
        )
        state.route_event(event)
        state.update_context(event)

        # --- Verification Oracle: cache tool results ---
        # Mode terminals also get oracle caching so their reads are tracked
        if config.VERIFICATION_ORACLE_ENABLED:
            try:
                from verification_oracle import on_post_tool as oracle_record
                oracle_record(
                    state_dir=state.state_dir,
                    session_id=req.session_id,
                    turn=state._turn_count,
                    tool_name=req.tool_name,
                    tool_input=req.tool_input,
                    tool_output_summary=summary,
                )
            except Exception:
                logger.debug("verification_oracle post_tool failed", exc_info=True)

        # --- Compaction Bridge: detect message count drop ---
        if getattr(config, "COMPACTION_BRIDGE_ENABLED", True):
            try:
                from compaction_bridge import on_post_tool_compaction_check
                on_post_tool_compaction_check(req.session_id, state._turn_count)
            except Exception:
                logger.debug("compaction_bridge post_tool failed", exc_info=True)

        # Novelty 1: Record code changes for causal chain tracking
        if not from_mode and req.tool_name in ("Edit", "Write") and file_path:
            try:
                from causal_chains import CausalChainTracker
                tracker = CausalChainTracker(state.state_dir)
                tracker.record_code_change(req.session_id, file_path, state._turn_count)
            except Exception:
                pass  # Best-effort, never blocks post_tool

        # Stream 5: Forward file diffs to Braintrust for Edit/Write
        if not from_mode and req.tool_name in ("Edit", "Write") and file_path:
            await ds.braintrust.forward_diff(
                file_path=file_path, tool_input=req.tool_input,
                session_id=req.session_id, project_id=pid,
            )

        # Auto-analyzers (OT, AS, TE, IM) — extracted to daemon_analyzers.py.
        # Run in a worker thread so synchronous I/O inside analyzers can't
        # pin the hook handler's event loop. 10s budget caps worst case.
        if not from_mode:
            from daemon_analyzers import run_post_tool_analyzers
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(
                        run_post_tool_analyzers,
                        state=state, tool_name=req.tool_name, file_path=file_path,
                        tool_input=req.tool_input, pid=pid, event_log=event_log,
                    ),
                    timeout=10.0,
                )
            except asyncio.TimeoutError:
                logger.warning("post_tool analyzers exceeded 10s — skipping for %s", pid)

        # Implicit adoption: when user edits a file or touches an identifier
        # that any mode recently flagged, record as implicit adoption. Preserves
        # origin_mode for cross-mode attribution (AS→PF chain gets AS assist credit).
        # Without this, modes that detect but don't deliver get zero GRPO signal.
        #
        # Generalized match: basename + path stem + identifier tokens from
        # old_string/new_string. This is the recording-pipeline broadening
        # (Fix A): without it, only modes that embed file basenames in their
        # injection text (effectively only insight_miner) get attribution.
        if not from_mode and req.tool_name in ("Edit", "Write") and file_path:
            sid = req.session_id
            if sid in _interactions and _interactions[sid]:
                import re as _re
                basename = file_path.rsplit("/", 1)[-1] if "/" in file_path else file_path
                # Build the match-token set. Tokens must be ≥4 chars to avoid
                # false positives from common short words ("the", "and", ".py").
                match_tokens: set[str] = set()
                if basename and len(basename) >= 4:
                    match_tokens.add(basename)
                    stem = basename.rsplit(".", 1)[0]
                    if len(stem) >= 4:
                        match_tokens.add(stem)
                # Identifier tokens from the edit payload — function/class names,
                # error strings, etc. Bound to 80 tokens to keep matching cheap.
                tool_input = req.tool_input or {}
                payload = " ".join(
                    str(tool_input.get(k, "")) for k in ("old_string", "new_string", "content")
                )
                if payload:
                    for tok in _re.findall(r"[A-Za-z_][A-Za-z0-9_]{3,}", payload)[:80]:
                        match_tokens.add(tok)
                if match_tokens:
                    for interaction in reversed(_interactions[sid][-5:]):
                        for delivered in interaction.injections_delivered:
                            inj_text = delivered.get("text", "")
                            if not inj_text:
                                continue
                            matched = next((t for t in match_tokens if t in inj_text), None)
                            if not matched:
                                continue
                            d_mode = delivered.get("mode", "")
                            o_mode = delivered.get("origin_mode", d_mode)
                            insight_id = delivered.get("insight_id", "")
                            # Dedup at injection_id (one credit per delivered injection
                            # per interaction, regardless of how many tokens matched).
                            already = any(
                                a.get("mode") == d_mode
                                and a.get("insight_id") == insight_id
                                for a in interaction.insights_adopted
                            )
                            if not already:
                                interaction.insights_adopted.append({
                                    "mode": d_mode,
                                    "origin_mode": o_mode,
                                    "text": f"implicit: user touched '{matched}' after {d_mode} flagged it",
                                    "explicit": False,
                                    "file": basename,
                                    "match_token": matched,
                                    "insight_id": insight_id,
                                })
                                log_event(event_log, "implicit_adoption", {
                                    "file": basename,
                                    "match_token": matched,
                                    "mode": d_mode,
                                    "origin_mode": o_mode,
                                    "session_id": sid,
                                    "project": pid,
                                    "turn": state._turn_count,
                                })
                        break  # Only check most recent delivery interaction

        # --- Immune Memory: build antigen from turn's tool calls, infer cognitive state ---
        if not from_mode and getattr(config, "IMMUNE_MEMORY_ENABLED", True):
            try:
                from immune_memory import get_engine, build_antigen_from_turn
                engine = get_engine(state.state_dir)
                tool_calls = [{"tool_name": req.tool_name, "file_path": file_path, "tool_input": req.tool_input}]
                snapshot = build_antigen_from_turn(
                    tool_calls=tool_calls,
                    session_id=req.session_id,
                    turn=state._turn_count,
                    response_length=len(summary or ""),
                )
                cognitive_state = engine.process_antigen(snapshot, project_id=pid)
                if cognitive_state.state in ("lost", "struggling"):
                    log_event(event_log, "immune_alert", {
                        "state": cognitive_state.state,
                        "confidence": round(cognitive_state.confidence, 3),
                        "evidence": cognitive_state.evidence,
                        "action": cognitive_state.suggested_action,
                        "turn": state._turn_count,
                    })
            except Exception:
                logger.debug("immune_memory post_tool failed", exc_info=True)

        return {}

    @app.post("/hook/stop")
    async def hook_stop(req: StopRequest) -> dict:
        state, _grpo, stop_interactions, _pid, _is_proj = ds.resolve_project(req.cwd)
        assistant_text = ""
        thinking_text = ""
        redacted_thinking_count = 0
        if req.transcript_path and ds.is_path_in_project(req.transcript_path):
            try:
                transcript = Path(req.transcript_path)
                if transcript.exists():
                    lines = transcript.read_text().strip().split("\n")
                    for line in reversed(lines):
                        try:
                            entry = json.loads(line)
                            if entry.get("role") == "assistant" and not assistant_text:
                                content = entry.get("content", [])
                                if isinstance(content, list):
                                    for block in content:
                                        if isinstance(block, dict):
                                            if block.get("type") == "text":
                                                assistant_text = block.get("text", "")[:2000]
                                            elif block.get("type") == "thinking":
                                                raw = block.get("thinking", "")
                                                if config.THINKING_MAX_ALLOC and len(raw) > config.THINKING_MAX_ALLOC:
                                                    raw = raw[-config.THINKING_MAX_ALLOC:]
                                                thinking_text = raw[-config.THINKING_CAPTURE_LIMIT:] if config.THINKING_CAPTURE_LIMIT else raw
                                            elif block.get("type") == "redacted_thinking":
                                                redacted_thinking_count += 1
                                elif isinstance(content, str):
                                    assistant_text = content[:2000]
                                if assistant_text:
                                    break
                        except (json.JSONDecodeError, KeyError):
                            continue
            except Exception:
                pass

        has_redacted = redacted_thinking_count > 0

        # Stream 1: Forward thinking blocks to Braintrust
        if thinking_text:
            await ds.braintrust.forward_thinking(
                thinking_text, turn=state._turn_count,
                session_id=req.session_id, project_id=_pid,
            )

        # Stream 1b: Forward redacted_thinking signal to Braintrust
        if has_redacted:
            await ds.braintrust.forward("redacted_thinking", {
                "count": redacted_thinking_count,
                "has_visible_thinking": bool(thinking_text),
            }, session_id=req.session_id, project_id=_pid)

        event = SentinelEvent(
            event_type="stop",
            session_id=req.session_id,
            payload={
                "transcript_path": req.transcript_path,
                "assistant_response": assistant_text,
                "thinking_preview": thinking_text,
                "has_redacted_thinking": has_redacted,
                "redacted_thinking_count": redacted_thinking_count,
            },
        )
        state.route_event(event)

        # Spec Amendment A1.1: emit a mode_stop event_log entry so transcript
        # discovery for mode-terminal sessions has a record carrying both cwd
        # and transcript_path. Loop Worker's I6 post-hoc transcript scan
        # depends on this — without the entry, the test would pass vacuously.
        # Generic improvement: any mode-terminal post-hoc analysis benefits.
        if is_mode_terminal(req.cwd):
            log_event(state.state_dir / "event_log.jsonl", "mode_stop", {
                "session_id": req.session_id,
                "cwd": req.cwd,
                "transcript_path": req.transcript_path,
            })

        # Run thinking block extractors immediately — no latency gap (P0 fix 1)
        if not is_mode_terminal(req.cwd) and thinking_text:
            from daemon_analyzers import run_thinking_analyzers
            run_thinking_analyzers(
                state=state,
                pid=_pid,
                event_log=state.state_dir / "event_log.jsonl",
            )

        # --- Skill Evolution: record session outcome for active skill invocation ---
        if not is_mode_terminal(req.cwd) and getattr(config, "SKILL_EVOLUTION_ENABLED", True):
            try:
                from skill_evolution import SkillEvolutionEngine, InvocationOutcome
                evo = SkillEvolutionEngine(state.state_dir)
                active = evo.get_active_invocation(req.session_id)
                if active:
                    outcome = InvocationOutcome(
                        skill_name=active["skill_name"],
                        variant_id=active["variant_id"],
                        session_id=req.session_id,
                        score=getattr(state, "_last_response_quality", 0.5),
                    )
                    evo.record_outcome(outcome)
                    log_event(state.state_dir / "event_log.jsonl", "skill_outcome_recorded", {
                        "skill": active["skill_name"],
                        "variant_id": active["variant_id"],
                        "score": round(outcome.score, 3),
                    })
            except Exception:
                logger.debug("skill_evolution stop outcome failed", exc_info=True)

        # Record intent-execution delta for cross-session trajectory (innov1)
        if not is_mode_terminal(req.cwd):
            try:
                from intent_trajectory import IntentTrajectory
                ctx = state.read_context()
                if ctx.get("turn_count", 0) >= 3:
                    it = IntentTrajectory(state=state)
                    delta = it.record_session_delta(req.session_id, ctx)
                    if delta.get("signal") in ("scope_explosion", "scope_creep"):
                        log_event(state.state_dir / "event_log.jsonl", "scope_drift", {
                            "session_id": req.session_id,
                            "signal": delta["signal"],
                            "scope_ratio": delta["scope_ratio"],
                            "project": _pid,
                        })
            except Exception:
                pass

        thinking_state = "thinking" if thinking_text else ("redacted" if has_redacted else "none")
        if assistant_text or has_redacted:
            log_event(state.state_dir / "event_log.jsonl", "assistant_response", {
                "turn": state._turn_count,
                "response_length": len(assistant_text),
                "response_preview": assistant_text[:200],
                "has_thinking": bool(thinking_text),
                "has_redacted_thinking": has_redacted,
                "redacted_thinking_count": redacted_thinking_count,
                "thinking_state": thinking_state,
                "session_id": req.session_id,
            })

        # Record session breadth data (Spec 03)
        sid = req.session_id
        if sid in stop_interactions and stop_interactions[sid]:
            for mode_name in config.MODES:
                mode_weights = state.load_sos(mode_name).weights
                session_injections = []
                for interaction in stop_interactions[sid]:
                    for adopted_entry in interaction.insights_adopted:
                        text = adopted_entry.get("text", "") if isinstance(adopted_entry, dict) else str(adopted_entry)
                        cat = extract_injection_category(text, mode_weights)
                        if cat:
                            session_injections.append({"category": cat, "adopted": True})
                    for dismissed_entry in interaction.insights_dismissed:
                        text = dismissed_entry.get("text", "") if isinstance(dismissed_entry, dict) else str(dismissed_entry)
                        cat = extract_injection_category(text, mode_weights)
                        if cat:
                            session_injections.append({"category": cat, "adopted": False})
                if session_injections:
                    state.append_session_breadth(mode_name, {
                        "session_id": sid,
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "injections": session_injections,
                    })

        return {}

    @app.post("/hook/thinking_capture")
    async def hook_thinking_capture(req: dict) -> dict:
        """Receive thinking block data from the interceptor proxy."""
        session_id = req.get("session_id", "")
        state = ds.resolve_project_by_session(session_id)
        if not state:
            return {"status": "no_session"}

        block_length = req.get("full_length", 0)
        model = req.get("model", "")

        # Store thinking block
        thinking_dir = state.state_dir / "thinking_blocks"
        thinking_dir.mkdir(parents=True, exist_ok=True)
        with (thinking_dir / "captured.jsonl").open("a") as f:
            f.write(json.dumps({
                "ts": req.get("ts", datetime.now(timezone.utc).isoformat()),
                "length": block_length,
                "model": model,
                "session_id": session_id,
                "preview": req.get("thinking_preview", "")[:500],
            }) + "\n")

        # --- Thinking Tripwire: evaluate block length ---
        if config.THINKING_TRIPWIRE_ENABLED:
            try:
                from thinking_tripwire import on_thinking_capture
                severity = on_thinking_capture(
                    state_dir=state.state_dir,
                    block_length=block_length,
                    turn=state._turn_count,
                    session_id=session_id,
                    model=model,
                )
                if severity:
                    log_event(state.state_dir / "event_log.jsonl", "tripwire_triggered", {
                        "severity": severity,
                        "block_length": block_length,
                        "turn": state._turn_count,
                        "session_id": session_id,
                    })
            except Exception:
                logger.debug("thinking_tripwire failed", exc_info=True)

        # --- S1: Thinking Block Compiler (segment classification + 4 channels) ---
        if getattr(config, "THINKING_COMPILER_ENABLED", True):
            try:
                from thinking_compiler import get_compiler
                compiler = get_compiler(state.state_dir)
                full_text = req.get("thinking_preview", "")
                if len(full_text) >= getattr(config, "COMPILER_MIN_BLOCK_LENGTH", 200):
                    compilation = compiler.compile_block(
                        text=full_text,
                        block_id=req.get("request_id", ""),
                        session_id=session_id,
                        project_id=state.state_dir.name,
                        turn=state._turn_count,
                    )

                    # --- S4: Phase Classifier (entropy-based cognitive phase) ---
                    if getattr(config, "PHASE_CLASSIFIER_ENABLED", True):
                        try:
                            from phase_classifier import get_classifier
                            classifier = get_classifier(state.state_dir)
                            phase_result = classifier.classify(compilation)

                            phase_path = state.state_dir / "current_phase.json"
                            phase_path.write_text(json.dumps({
                                "phase": phase_result.phase.value,
                                "confidence": phase_result.confidence,
                                "entropy": phase_result.entropy,
                                "turn": state._turn_count,
                            }))

                            if phase_result.transition_from is not None:
                                transition_event = SentinelEvent(
                                    event_type="phase_transition",
                                    session_id=session_id,
                                    payload={
                                        "from_phase": phase_result.transition_from.value,
                                        "to_phase": phase_result.phase.value,
                                        "entropy": phase_result.entropy,
                                        "confidence": phase_result.confidence,
                                    },
                                )
                                state.route_event(transition_event)
                        except Exception:
                            logger.debug("phase_classifier failed", exc_info=True)

                    # --- S2: Tactic Profiler (register tactic deployments) ---
                    if getattr(config, "TACTIC_PROFILER_ENABLED", True) and compilation.tactic_usages:
                        try:
                            from tactic_profiler import TacticProfiler
                            profiler = TacticProfiler(state.state_dir)
                            for usage in compilation.tactic_usages:
                                profiler.register_deployment(
                                    usage.tactic_pattern, usage.domain,
                                    block_id=compilation.block_id,
                                )
                        except Exception:
                            logger.debug("tactic_profiler failed", exc_info=True)

                    log_event(state.state_dir / "event_log.jsonl", "compilation_complete", {
                        "turn": state._turn_count,
                        "block_length": block_length,
                        "segments": len(compilation.segments),
                        "extraction_yield": round(compilation.extraction_yield, 3),
                        "contrastive_pairs": len(compilation.contrastive_pairs),
                        "uncertainties": len(compilation.uncertainties),
                        "tactic_usages": len(compilation.tactic_usages),
                        "compilation_time_ms": compilation.compilation_time_ms,
                    })
            except Exception:
                logger.debug("thinking_compiler failed", exc_info=True)

        return {"status": "captured", "length": block_length}
