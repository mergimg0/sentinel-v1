"""Injection selection, ranking, filtering, and delivery.

Extracted from daemon_hooks.py to keep the hot-path handler under 500 lines.
Called once per user_prompt hook to select which injections to deliver.

Helper functions live in injection_helpers.py for independent testing.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import config
from meta_grpo import MetaGRPO, extract_injection_category
from injection_helpers import (
    confidence_stage as _confidence_stage_impl,
    detect_origin_mode as _detect_origin_mode,
    detect_turn_theme as _detect_turn_theme,
    detect_session_phase as _detect_session_phase,
    predict_next_phase as _predict_next_phase,
    compact_summary as _compact_summary,
    compute_injection_relevance as _compute_injection_relevance,
    injection_type_multiplier as _injection_type_multiplier,
    cluster_cooperatives as _cluster_cooperatives,
)

logger = logging.getLogger("sentinel")


def _confidence_stage(state, mode: str = "prompt_forge") -> tuple[str, float]:
    """Determine confidence stage — delegates to injection_helpers."""
    try:
        gap = state.load_sos(mode).convergence_gap
    except Exception:
        gap = state.load_sos("prompt_forge").convergence_gap
    return _confidence_stage_impl(state._turn_count, gap)




def select_and_deliver(
    state,
    interactions: dict,
    sid: str,
    pid: str,
    prompt: str,
    auto_result,
    stuck_result,
    event_log: Path,
    from_mode: bool,
    log_event_fn,
) -> tuple[list[dict], str]:
    """Select, rank, filter, and deliver injections for a user_prompt turn.

    Returns (selected_candidates, additional_context_text).
    """
    # Sleep cycle: suppress injections during maintenance window (innov7)
    sleep_interval = config.SLEEP_CYCLE_INTERVAL
    sleep_duration = config.SLEEP_DURATION
    in_sleep = (state._turn_count > 0 and
                state._turn_count % sleep_interval < sleep_duration)
    if in_sleep:
        if state._turn_count % sleep_interval == 0:
            try:
                from sleep_cycle import run_sleep_cycle
                sleep_summary = run_sleep_cycle(state)
                log_event_fn(event_log, "sleep_cycle", {
                    "turn": state._turn_count,
                    "actions": sleep_summary.get("actions", []),
                    "project": pid,
                })
            except Exception:
                logger.warning("sleep_cycle failed — skipping maintenance", exc_info=True)
        return [], ""  # No injections during sleep

    _stage, _conf_multiplier = _confidence_stage(state, "prompt_forge")

    # --- Build candidates ---
    candidates: list[dict] = []
    _auto_threshold = 0.95 if _stage == "cold" else config.AUTO_INJECT_CONFIDENCE_MIN

    pending = state.read_pending_injections()
    if pending:
        for inj in pending:
            raw_conf = inj.get("confidence", 0.5)
            inj_mode = inj.get("mode", "prompt_forge")
            _, mode_multiplier = _confidence_stage(state, inj_mode)
            adj_conf = min(0.99, raw_conf * mode_multiplier)
            candidates.append({
                "text": inj["injectable_text"],
                "mode": inj_mode,
                "confidence": adj_conf,
                "curated": True,
                "insight_id": inj.get("insight_id", ""),
                "parent_id": inj.get("parent_id", ""),
                "origin_mode": inj.get("origin_mode") or _detect_origin_mode(inj.get("injectable_text", ""), delivering_mode=inj_mode) or inj_mode,
                "queued_at": inj.get("queued_at", ""),
            })

    # Filter out already-delivered insight_ids (OT-SEC-006 belt-and-suspenders)
    if candidates:
        _delivered_ids = state._delivered_ids_cached()
        candidates = [c for c in candidates if c.get("insight_id") not in _delivered_ids]

    if auto_result and auto_result.should_inject:
        adj_conf = min(0.99, auto_result.confidence * _conf_multiplier)
        if adj_conf >= _auto_threshold:
            candidates.append({
                "text": auto_result.injectable_text,
                "mode": "prompt_forge",
                "confidence": adj_conf,
                "curated": False,
            })

    if stuck_result and stuck_result.should_inject:
        adj_conf = min(0.99, stuck_result.confidence * _conf_multiplier)
        if adj_conf >= _auto_threshold:
            candidates.append({
                "text": stuck_result.injectable_text,
                "mode": "idea_reactor",
                "confidence": adj_conf,
                "curated": False,
            })

    # Cognitive load cliff warning (innov2)
    try:
        from cognitive_load import compute_cognitive_load
        ctx = state.read_context()
        load = compute_cognitive_load(ctx.get("recent_tools", []), state._turn_count)
        if load >= 0.65:
            candidates.append({
                "text": (
                    f"[SENTINEL:TOKEN_ECONOMIST] COGNITIVE LOAD WARNING — "
                    f"Load at {load:.0%} (cliff at 70%). "
                    f"Consider completing current task before starting new ones."
                ),
                "mode": "token_economist",
                "confidence": min(0.95, 0.7 + load * 0.3),
                "curated": False,
            })
    except Exception:
        logger.debug("cognitive_load injection failed", exc_info=True)

    # Intent trajectory scope warning (innov1)
    try:
        from intent_trajectory import IntentTrajectory
        it = IntentTrajectory(state=state)
        drift = it.compute_drift()
        if drift.get("drift") == "systematic_underestimation" and drift.get("explosion_rate", 0) > 0.4:
            from models import Insight
            state.queue_injection(Insight(
                insight_id="trajectory-scope-warn",
                mode="idea_reactor",
                injectable_text=(
                    f"[SENTINEL:IDEA_REACTOR] SCOPE WARNING — Your last {drift['sessions_analyzed']} sessions "
                    f"averaged {drift['mean_scope_ratio']:.1f}x the expected file scope. "
                    f"Consider breaking this task into smaller pieces before starting."
                ),
                confidence=0.82,
                status="approved",
            ))
    except Exception:
        logger.debug("intent_trajectory injection failed", exc_info=True)

    if not candidates:
        return [], ""

    # --- Ranking ---
    meta = MetaGRPO(state_manager=state)
    meta_weights = meta.load_meta_weights()
    curated_bonus = 1.2

    # Stale injection filter: remove pending that reference already-modified files.
    # Exempt auto-generated candidates (curated=False) — they mention files BY DESIGN.
    files_modified = set(state._files_touched)
    if files_modified:
        def _mentions_modified_file(text: str) -> bool:
            for f in files_modified:
                basename = f.rsplit("/", 1)[-1] if "/" in f else f
                if basename and len(basename) > 3 and basename in text:
                    return True
            return False
        pre_filter = len(candidates)
        candidates = [c for c in candidates
                      if not c.get("curated") or not _mentions_modified_file(c["text"])]
        filtered_count = pre_filter - len(candidates)
        if filtered_count > 0:
            log_event_fn(event_log, "stale_injection_filtered", {
                "turn": state._turn_count, "filtered": filtered_count,
                "files_modified": list(files_modified)[:10], "project": pid,
            })

    # Exploration budget: every Nth turn, use uniform weights
    exploration_turn = (state._turn_count > 0 and state._turn_count % config.EXPLORATION_TURN_INTERVAL == 0)
    if exploration_turn:
        uniform_weight = 1.0 / max(len(config.MODES), 1)
        for c in candidates:
            bonus = curated_bonus if c.get("curated") else 1.0
            c["priority"] = uniform_weight * c["confidence"] * bonus
        log_event_fn(event_log, "exploration_turn", {
            "turn": state._turn_count, "project": pid, "candidates": len(candidates),
        })
    else:
        # Vickrey auction: reputation-adjusted bids (innov6)
        try:
            from vickrey_auction import load_reputations, compute_bid
            reputations = load_reputations(state.state_dir)
        except Exception:
            reputations = {mode: 1.0 for mode in config.MODES}

        for c in candidates:
            mode_weight = meta_weights.get(c["mode"], 1.0 / max(len(config.MODES), 1))
            rep = reputations.get(c["mode"], 1.0)
            cat = extract_injection_category(c["text"], state.load_sos(c["mode"]).weights)
            breadth_val = state.load_sos(c["mode"]).category_breadth.get(cat, 0.5) if cat else 0.5
            breadth_mult = 0.5 if breadth_val < config.BREADTH_FRAGILE else (1.1 if breadth_val > config.BREADTH_LEARNED else 1.0)
            c["bid"] = compute_bid(c["confidence"], mode_weight, rep, c.get("curated", True))
            c["priority"] = c["bid"] * breadth_mult

    # Half-life: relevance decay adjusts priority (P5)
    now_hl = datetime.now(timezone.utc)
    files_set = set(state._files_touched)
    for c in candidates:
        queued = c.get("queued_at", "")
        if queued:
            relevance = _compute_injection_relevance(c["text"], queued, files_set, now_hl)
            type_mult = _injection_type_multiplier(c["text"])
            effective_relevance = min(1.0, relevance * type_mult)
            c["relevance"] = round(effective_relevance, 4)
            c["priority"] *= effective_relevance
        else:
            c["relevance"] = 1.0

    # Theme coherence
    turn_theme = _detect_turn_theme(prompt, interactions.get(sid, []))
    if turn_theme != "mixed":
        for c in candidates:
            if c["mode"] == turn_theme:
                c["priority"] *= 1.5
            else:
                c["priority"] *= 0.7
        log_event_fn(event_log, "theme_detected", {
            "turn": state._turn_count, "theme": turn_theme,
            "candidates": len(candidates), "project": pid,
        })

    # Session phase affinity
    ctx_for_phase = state.read_context()
    session_phase = _detect_session_phase(ctx_for_phase, state._turn_count)
    PHASE_AFFINITY = {
        "orientation": {"arch_sentinel": 1.3, "insight_miner": 1.2},
        "planning": {"idea_reactor": 1.4, "arch_sentinel": 1.2},
        "implementation": {"prompt_forge": 1.3, "idea_reactor": 1.2},
        "verification": {"orange_team": 1.4, "arch_sentinel": 1.2, "token_economist": 1.2},
        "commit": {"orange_team": 1.3, "token_economist": 1.2},
    }
    affinities = PHASE_AFFINITY.get(session_phase, {})
    for c in candidates:
        c["priority"] *= affinities.get(c["mode"], 1.0)

    # Phase transition tracking
    prev_phase = getattr(state, '_last_session_phase', 'orientation')
    if session_phase != prev_phase:
        log_event_fn(event_log, "phase_transition", {
            "from": prev_phase, "to": session_phase,
            "turn": state._turn_count, "project": pid,
        })
        next_phase = _predict_next_phase(session_phase, 0)
        if next_phase != session_phase:
            log_event_fn(event_log, "phase_predicted", {
                "current": session_phase, "predicted_next": next_phase,
                "turn": state._turn_count, "project": pid,
            })
    state._last_session_phase = session_phase

    # --- Filtering ---

    # Dismissal cooldown
    if sid in interactions and candidates:
        recent_dismissals: dict[str, int] = {}
        for inter in interactions[sid][-config.COOLDOWN_AFTER_DISMISSALS:]:
            for d in inter.insights_dismissed:
                m = d.get("mode", "")
                if m:
                    recent_dismissals[m] = max(recent_dismissals.get(m, 0), inter.turn or 0)
        pre_cooldown = len(candidates)
        candidates = [
            c for c in candidates
            if c["mode"] not in recent_dismissals
            or (state._turn_count - recent_dismissals[c["mode"]]) >= config.COOLDOWN_AFTER_DISMISSALS
        ]
        cooled = pre_cooldown - len(candidates)
        if cooled > 0:
            log_event_fn(event_log, "dismissal_cooldown", {
                "turn": state._turn_count, "cooled": cooled,
                "modes": list(recent_dismissals.keys()), "project": pid,
            })

    # Same-category gap
    if sid in interactions and candidates:
        recent_categories: dict[str, int] = {}
        for inter in interactions[sid][-config.MIN_TURNS_BETWEEN_SAME_CATEGORY:]:
            for inj in inter.injections_delivered:
                cat = extract_injection_category(inj.get("text", ""), state.load_sos(inj.get("mode", "")).weights)
                if cat:
                    recent_categories[cat] = max(recent_categories.get(cat, 0), inter.turn or 0)
        pre_gap = len(candidates)
        def _category_gap_ok(c: dict) -> bool:
            cat = extract_injection_category(c["text"], state.load_sos(c["mode"]).weights)
            if not cat or cat not in recent_categories:
                return True
            return (state._turn_count - recent_categories[cat]) >= config.MIN_TURNS_BETWEEN_SAME_CATEGORY
        candidates = [c for c in candidates if _category_gap_ok(c)]
        gapped = pre_gap - len(candidates)
        if gapped > 0:
            log_event_fn(event_log, "same_category_gap", {
                "turn": state._turn_count, "gapped": gapped,
                "categories": list(recent_categories.keys()), "project": pid,
            })

    # Pillar 3H: Size factor — penalize oversized, reward concise
    for c in candidates:
        char_len = len(c["text"])
        if char_len <= config.SIZE_BONUS_THRESHOLD:
            c["priority"] *= 1.2
        elif char_len <= 1000:
            pass  # Normal
        elif char_len <= config.SIZE_PENALTY_THRESHOLD:
            c["priority"] *= 0.85
        else:
            c["priority"] *= 0.7

    # Green contract: graduated quality multiplier
    try:
        from green_contract import assess_green_level, green_priority_multiplier
        ctx_lib_ids: set[str] = set()
        adopted_ids: set[str] = set()
        for _mode_name in config.MODES:
            for entry in state.read_context_library(_mode_name):
                ctx_lib_ids.add(entry.entry_id)
        for s_interactions in interactions.values():
            for inter in s_interactions:
                for a in inter.insights_adopted:
                    aid = a.get("insight_id", a.get("id", ""))
                    if aid:
                        adopted_ids.add(aid)
        for c in candidates:
            level = assess_green_level(c, ctx_lib_ids, adopted_ids)
            c["green_level"] = level.value
            c["priority"] *= green_priority_multiplier(level)
    except Exception:
        pass  # Green contract is advisory

    candidates.sort(key=lambda c: c["priority"], reverse=True)

    # Interference detection
    if len(candidates) > 1:
        inj_dicts = [
            {"turn": state._turn_count, "mode": c["mode"], "injectable_text": c["text"]}
            for c in candidates
        ]
        interferences = meta.detect_interference(inj_dicts)
        suppressed_modes: set[str] = set()
        for iface in interferences:
            for pair in iface.get("pairs", []):
                if pair.get("contention", 0) > 0.5:
                    m1, m2 = pair["modes"]
                    p1 = next((c.get("parent_id") for c in candidates if c["mode"] == m1), "")
                    p2 = next((c.get("parent_id") for c in candidates if c["mode"] == m2), "")
                    if p1 and p2 and p1 == p2:
                        continue
                    idx1 = next((i for i, c in enumerate(candidates) if c["mode"] == m1), None)
                    idx2 = next((i for i, c in enumerate(candidates) if c["mode"] == m2), None)
                    if idx1 is not None and idx2 is not None:
                        lower_priority_mode = m2 if idx1 < idx2 else m1
                        suppressed_modes.add(lower_priority_mode)
                        log_event_fn(event_log, "interference_suppressed", {
                            "turn": state._turn_count,
                            "pair": pair["modes"],
                            "contention": pair.get("contention", 0),
                            "file_overlap": pair.get("file_overlap", False),
                            "suppressed_mode": lower_priority_mode,
                            "project": pid,
                        })
        if suppressed_modes:
            candidates = [c for c in candidates if c["mode"] not in suppressed_modes]

    # Cooperative clustering: merge cooperative candidates into compounds (P6)
    cooperative_results = []
    try:
        cooperative_results = [
            iface for iface in interferences
            if any(p.get("cooperative") for p in iface.get("pairs", []))
        ]
    except NameError:
        pass  # interferences not defined (< 2 candidates, skipped interference block)
    if cooperative_results and len(candidates) > 1:
        pre_cluster = len(candidates)
        candidates = _cluster_cooperatives(candidates, cooperative_results, state._turn_count)
        compounds = [c for c in candidates if c.get("compound")]
        if compounds:
            log_event_fn(event_log, "cooperative_clustering", {
                "turn": state._turn_count,
                "compounds": len(compounds),
                "pre_cluster_candidates": pre_cluster,
                "post_cluster_candidates": len(candidates),
                "compound_modes": [c.get("compound_modes", []) for c in compounds],
                "project": pid,
            })

    # Delivery diversity tax: discount priority for modes exceeding 50% of recent deliveries
    mode_delivery_counts: dict[str, int] = {}
    total_deliveries = 0
    if sid in interactions:
        for inter in interactions[sid]:
            for inj in inter.injections_delivered:
                m = inj.get("mode", "")
                mode_delivery_counts[m] = mode_delivery_counts.get(m, 0) + 1
                total_deliveries += 1
    if total_deliveries >= 4:  # Only apply after minimum sample
        for c in candidates:
            mode_share = mode_delivery_counts.get(c["mode"], 0) / total_deliveries
            if mode_share > 0.5:
                # Progressive discount: 50% share = 0.85x, 70% = 0.65x, 90% = 0.45x
                discount = 1.0 - (mode_share - 0.5) * 2.0
                c["priority"] *= max(0.4, discount)

    # Per-mode session token budget
    mode_chars_used: dict[str, int] = {}
    fs_chars_used: int = 0
    if sid in interactions:
        for inter in interactions[sid]:
            for inj in inter.injections_delivered:
                m = inj.get("mode", "")
                chars = len(inj.get("text", ""))
                mode_chars_used[m] = mode_chars_used.get(m, 0) + chars
                # Track ForgeStream-sourced injection chars separately
                if inj.get("insight_id", "").startswith("fs-"):
                    fs_chars_used += chars
    session_char_budget = config.MAX_TOKENS_PER_SESSION * 4
    default_mode_budget = session_char_budget // max(len(config.MODES), 1)
    mode_budgets = {m: int(session_char_budget * w) for m, w in meta_weights.items()}
    fs_char_cap = config.FORGESTREAM_TOKEN_SUBCAP * 4
    candidates = [
        c for c in candidates
        if (mode_chars_used.get(c["mode"], 0) + len(c["text"])
            <= mode_budgets.get(c["mode"], default_mode_budget))
        and (not c.get("insight_id", "").startswith("fs-")
             or fs_chars_used + len(c["text"]) <= fs_char_cap)
    ]

    # --- Selection: 3-layer adaptive noise budget (innov3 → innov4 → innov2) ---

    # Layer 1: Metabolic throttle — session-level tax ceiling (innov3)
    try:
        from injection_metabolism import compute_metabolic_state
        metabolic = compute_metabolic_state(state, list(interactions.get(sid, [])))
        if metabolic["recommendation"] == "throttle":
            config_curated = max(1, config.MAX_CURATED_PER_TURN - 1)
        elif metabolic["recommendation"] == "boost":
            config_curated = config.MAX_CURATED_PER_TURN + 1
        else:
            config_curated = config.MAX_CURATED_PER_TURN
    except Exception:
        logger.warning("injection_metabolism failed — using default curated budget", exc_info=True)
        config_curated = config.MAX_CURATED_PER_TURN

    # Layer 2: PID Governor — turn-level quality signal (innov4)
    try:
        from pid_governor import InjectionPIDGovernor
        gov_path = state.state_dir / "pid_governor.json"
        gov = InjectionPIDGovernor.load(gov_path)
        recent_quality = 0.75
        if sid in interactions and interactions[sid]:
            recent_quals = [i.response_quality for i in interactions[sid][-3:] if i.response_quality is not None]
            if recent_quals:
                recent_quality = sum(recent_quals) / len(recent_quals)
        pid_slots = gov.compute(recent_quality)
        gov.save(gov_path)
    except Exception:
        logger.warning("pid_governor failed — using default noise budget", exc_info=True)
        pid_slots = config_curated + config.MAX_AUTO_INJECT_PER_TURN

    # Layer 3: Cognitive load floor override (innov2)
    try:
        from cognitive_load import compute_cognitive_load
        ctx = state.read_context()
        load = compute_cognitive_load(ctx.get("recent_tools", []), state._turn_count)
        if load >= 0.7:
            cognitive_max = 1
        elif load >= 0.5:
            cognitive_max = 2
        else:
            cognitive_max = 99  # No override
    except Exception:
        logger.warning("cognitive_load floor check failed — no override", exc_info=True)
        cognitive_max = 99

    noise_budget = min(pid_slots, config_curated + config.MAX_AUTO_INJECT_PER_TURN, cognitive_max)
    noise_budget = max(1, noise_budget)  # Always allow at least 1

    selected = candidates[:noise_budget]
    suppressed = candidates[noise_budget:]

    # Pillar 3H: Biodiversity reserve — ensure starved modes get delivery
    if noise_budget >= 2 and sid in interactions:
        mode_delivery_recency: dict[str, int] = {}
        for inter in reversed(interactions[sid]):
            for inj in inter.injections_delivered:
                m = inj.get("mode", "")
                if m and m not in mode_delivery_recency:
                    mode_delivery_recency[m] = state._turn_count - (inter.turn or 0)
        starved_modes = [
            mode for mode in config.MODES
            if mode not in mode_delivery_recency or mode_delivery_recency[mode] > config.BIODIVERSITY_STARVATION_TURNS
        ]
        if starved_modes:
            starved_candidates = [c for c in suppressed if c["mode"] in starved_modes]
            if starved_candidates:
                starved_pick = max(starved_candidates, key=lambda c: c.get("priority", 0))
                if len(selected) > 1:
                    displaced = selected[-1]
                    # Guard: never displace a high-confidence injection with a
                    # lower-confidence starved one.  The biodiversity mechanism
                    # exists to keep starved modes visible, but it must not
                    # silently drop critical security findings.
                    # Condition: only displace when the displaced candidate's
                    # confidence is below 0.85 OR the starved pick has equal or
                    # higher confidence.
                    if (displaced.get("confidence", 0) < 0.85
                            or starved_pick.get("confidence", 0) >= displaced.get("confidence", 0)):
                        selected[-1] = starved_pick
                        log_event_fn(event_log, "biodiversity_reserve", {
                            "turn": state._turn_count,
                            "starved_mode": starved_pick["mode"],
                            "displaced_mode": displaced.get("mode", ""),
                            "displaced_confidence": round(displaced.get("confidence", 0), 3),
                            "starved_confidence": round(starved_pick.get("confidence", 0), 3),
                            "project": pid,
                        })
                    else:
                        log_event_fn(event_log, "biodiversity_blocked", {
                            "turn": state._turn_count,
                            "starved_mode": starved_pick["mode"],
                            "blocked_by_mode": displaced.get("mode", ""),
                            "blocked_confidence": round(displaced.get("confidence", 0), 3),
                            "starved_confidence": round(starved_pick.get("confidence", 0), 3),
                            "reason": "displaced candidate confidence >= 0.85 and exceeds starved pick",
                            "project": pid,
                        })

    # Write back unselected curated injections
    if pending:
        selected_ids = {c.get("insight_id") for c in selected if c.get("curated") and c.get("insight_id")}
        delivered_texts = {c["text"] for c in selected if c.get("curated")}
        surviving = []
        for inj in pending:
            iid = inj.get("insight_id", "")
            if iid:
                if iid not in selected_ids:
                    surviving.append(inj)
            else:
                if inj.get("injectable_text") not in delivered_texts:
                    surviving.append(inj)
        state.rewrite_pending_injections(surviving)

    # --- InjectionV2 formatting: structured [SENTINEL] format with suggestions ---
    if getattr(config, "INJECTION_FORMAT_V2_ENABLED", True):
        try:
            from injection_format import InjectionV2
            for c in selected:
                if not c["text"].startswith("[SENTINEL]"):
                    v2 = InjectionV2.from_raw(
                        text=c["text"],
                        mode=c["mode"],
                        confidence=c.get("confidence", 0.0),
                        q_value=c.get("q_value", 0.5),
                    )
                    c["text"] = v2.format()
        except Exception:
            logger.debug("injection_format v2 failed — using raw text", exc_info=True)

    # --- Delivery ---
    max_chars = config.MAX_TOKENS_PER_TURN * 4
    parts: list[str] = []
    chars_used = 0
    for c in selected:
        text = c["text"]
        remaining = max_chars - chars_used - (1 if parts else 0)
        if remaining <= 0:
            break
        if len(text) <= remaining:
            parts.append(text)
            chars_used += len(text) + (1 if len(parts) > 1 else 0)
        else:
            # Compact summary for oversized injections: first meaningful line + pointer
            iid = c.get("insight_id", "auto")
            compact = _compact_summary(text, iid, max_len=remaining - 20)
            parts.append(compact)
            break

    additional = "\n".join(parts)

    if parts and not from_mode and sid in interactions and interactions[sid]:
        interactions[sid][-1].injections_delivered = [
            {
                "mode": c["mode"], "text": c["text"],
                "insight_id": c.get("insight_id", ""),
                "parent_id": c.get("parent_id", ""),
                "origin_mode": c.get("origin_mode", c["mode"]),
                "category": extract_injection_category(c["text"], state.load_sos(c["mode"]).weights) or "",
            }
            for c in selected
        ]

    if parts:
        log_event_fn(event_log, "injection_delivered", {
            "turn": state._turn_count, "session_id": sid, "project": pid,
            "selected": [{"text": c["text"], "text_preview": c["text"][:80], "mode": c["mode"], "priority": round(c["priority"], 4), "insight_id": c.get("insight_id", ""), "parent_id": c.get("parent_id", ""), "origin_mode": c.get("origin_mode", c["mode"])} for c in selected],
            "suppressed_count": len(suppressed),
            "total_chars": len(additional),
        })

    # Write delivery receipts
    if selected:
        delivery_path = state.state_dir / "injection_deliveries.jsonl"
        with delivery_path.open("a") as f:
            for c in selected:
                receipt = {
                    "insight_id": c.get("insight_id", "auto"),
                    "mode": c["mode"], "text": c["text"],
                    "confidence": c["confidence"],
                    "curated": c.get("curated", False),
                    "priority": round(c.get("priority", 0), 4),
                    "delivered_at": datetime.now(timezone.utc).isoformat(),
                    "turn": state._turn_count, "session_id": sid, "project": pid,
                    "parent_id": c.get("parent_id", ""),
                    "origin_mode": c.get("origin_mode", c["mode"]),
                }
                f.write(json.dumps(receipt) + "\n")

        # Novelty 1: Record deliveries for causal chain tracking
        try:
            from causal_chains import CausalChainTracker
            tracker = CausalChainTracker(state.state_dir)
            for c in selected:
                tracker.record_injection_delivery(
                    injection_id=c.get("insight_id", "auto"),
                    mode=c["mode"],
                    text=c["text"],
                    turn=state._turn_count,
                )
        except Exception:
            pass  # Best-effort, never blocks delivery

    return selected, additional
