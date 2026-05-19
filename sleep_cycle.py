"""Sleep Cycle — coordinated maintenance during injection suppression.

SOS framing: Sleep is a constraint predicate C_sleep(π) ≡ (turn mod interval = 0)
that periodically suppresses injection delivery (Theorem 2.11). During suppression,
the orbit continues to converge on the underlying evaluator — sleep does not break
Monotone Improvement. The maintenance phases (waste clearance, consolidation,
homeostasis) improve the quality of E itself, raising the basin ceiling M for
subsequent waking cycles.

Three phases matching biological sleep functions:
1. Waste clearance: stale/duplicate cleanup
2. Memory consolidation: AutoResearch + health metrics
3. Synaptic homeostasis: cache trimming + sensitivity reset
"""
from __future__ import annotations

import logging
from state import StateManager
import config

logger = logging.getLogger("sentinel")


def _generate_stale_digest(state: StateManager, top_n: int = 10) -> str | None:
    """Generate compressed digest of top stale entries by confidence."""
    entries = state.read_stale_pileup()
    if not entries:
        return None

    by_conf = sorted(entries, key=lambda e: e.get('confidence', 0), reverse=True)[:top_n]

    by_mode: dict[str, list[dict]] = {}
    for e in by_conf:
        m = e.get('mode', 'unknown')
        by_mode.setdefault(m, []).append(e)

    lines = ["[SENTINEL:STALE_DIGEST] Top unaddressed themes from stale pileup:\n"]
    for mode, mode_entries in by_mode.items():
        lines.append(f"\n{mode} ({len(mode_entries)} entries):")
        all_words: dict[str, int] = {}
        for e in mode_entries:
            text = e.get('injectable_text', e.get('text', ''))
            for word in text.lower().split():
                if len(word) > 4 and word not in {'sentinel', 'inject', 'should', 'would', 'could'}:
                    all_words[word] = all_words.get(word, 0) + 1
        top_keywords = sorted(all_words.items(), key=lambda x: -x[1])[:5]
        theme = ', '.join(k for k, _ in top_keywords)
        lines.append(f"  Theme: {theme}")
        for e in mode_entries[:3]:
            text = e.get('injectable_text', e.get('text', ''))[:100]
            lines.append(f"  [{e.get('confidence', 0):.2f}] {text}")

    lines.append(f"\nTotal stale entries: {len(entries)}. Full pileup: /stale_pileup")
    digest = "\n".join(lines)
    return digest if len(digest) > 100 else None


def run_sleep_cycle(state: StateManager) -> dict:
    """Run all maintenance tasks. Call once at sleep onset."""
    summary = {"phase": "sleep", "actions": []}

    # Phase 1: Waste Clearance
    rotated = state.rotate_stale_injections()
    if rotated:
        summary["actions"].append({"type": "stale_rotation", "count": rotated})

    reconciled = state.reconcile_implemented_injections()
    if reconciled:
        summary["actions"].append({"type": "reconciliation", "count": reconciled})

    # Consensus detection: promote cross-mode convergent themes
    try:
        from models import Insight
        from state_metrics import detect_stale_consensus
        consensus_clusters = detect_stale_consensus(state)
        for cluster in consensus_clusters:
            modes_str = ", ".join(cluster["modes"])
            member_ids = [e["insight_id"] for e in cluster["entries"][:5]]
            text = (
                f"[SENTINEL:CONSENSUS] {cluster['mode_count']}-mode convergence detected "
                f"({modes_str}): {cluster['count']} independent stale entries converged on "
                f"the same theme. Max confidence: {cluster['max_confidence']:.2f}. "
                f"Source IDs: {', '.join(member_ids[:3])}. "
                f"This theme was independently flagged by {cluster['mode_count']} modes — "
                f"consider prioritizing."
            )
            state.queue_injection(Insight(
                insight_id=f"consensus-{'-'.join(m[:3] for m in cluster['modes'][:3])}-{len(consensus_clusters)}",
                mode="coach",  # Coach mode owns cross-mode synthesis
                injectable_text=text,
                confidence=min(0.98, cluster["max_confidence"] * 1.1),  # Boosted confidence
                status="approved",
            ))
            summary["actions"].append({
                "type": "consensus_promoted",
                "modes": cluster["modes"],
                "entries": cluster["count"],
                "strength": cluster["strength"],
            })
    except Exception:
        logger.warning("Consensus detection failed during sleep cycle", exc_info=True)

    # Dedup context libraries
    for mode in config.MODES:
        try:
            entries = state.read_context_library(mode)
            if len(entries) < 5:
                continue
            seen: set[frozenset] = set()
            dupes = 0
            for entry in entries:
                sig = frozenset(entry.content.lower().split()[:15])
                if sig in seen:
                    state.archive_context_entry(mode, entry.entry_id)
                    dupes += 1
                else:
                    seen.add(sig)
            if dupes:
                summary["actions"].append({"type": "context_dedup", "mode": mode, "removed": dupes})
        except Exception:
            continue

    # Phase 1b: Session Compaction (event queue maintenance)
    try:
        from session_compaction import compact_mode_queues
        compaction_results = compact_mode_queues(state.state_dir)
        compacted_modes = [m for m, r in compaction_results.items() if r.compacted]
        if compacted_modes:
            total_saved = sum(r.estimated_saved_kb for r in compaction_results.values())
            summary["actions"].append({
                "type": "compaction",
                "modes": compacted_modes,
                "saved_kb": round(total_saved, 1),
            })
    except Exception:
        logger.debug("Session compaction failed during sleep cycle", exc_info=True)

    # Phase 2: Memory Consolidation
    try:
        from autoresearch import AutoResearchLoop
        ar = AutoResearchLoop(state_manager=state)
        findings = ar.run_cycle()
        if findings:
            summary["actions"].append({"type": "autoresearch", "findings": len(findings)})
    except Exception as e:
        logger.debug(f"Sleep AutoResearch: {e}")

    try:
        from mode_health import ModeHealthTracker
        tracker = ModeHealthTracker(state_dir=state.state_dir)
        health = tracker.compute_all()
        corrections = tracker.suggest_corrections(health)
        if corrections:
            summary["actions"].append({"type": "health_check", "corrections": len(corrections)})
    except Exception as e:
        logger.debug(f"Sleep health check: {e}")

    # Pillar 1B: Stale pileup digest
    try:
        digest = _generate_stale_digest(state, top_n=config.STALE_DIGEST_TOP_N)
        if digest:
            from models import Insight
            state.queue_injection(Insight(
                insight_id=f"stale-digest-{state._turn_count}",
                mode="insight_miner",
                injectable_text=digest,
                confidence=0.80,
                status="approved",
            ))
            summary["actions"].append({"type": "stale_digest", "chars": len(digest)})
    except Exception as e:
        logger.debug(f"Sleep stale digest: {e}")

    # Cross-project pattern transfer: auto-seed new projects from mature ones
    try:
        from pattern_transfer import extract_patterns, seed_patterns
        # This needs access to all project states — pass via state.state_dir parent
        projects_dir = state.state_dir.parent
        if projects_dir.exists():
            for proj_dir in projects_dir.iterdir():
                if not proj_dir.is_dir() or proj_dir == state.state_dir:
                    continue
                try:
                    target = StateManager(state_dir=proj_dir)
                    target_scoring = target.read_scoring_history(n=200)
                    source_scoring = state.read_scoring_history(n=200)
                    if len(source_scoring) >= 20 and len(target_scoring) < 10 and len(target_scoring) > 0:
                        source_pid = state.state_dir.name
                        target_pid = proj_dir.name
                        patterns = extract_patterns(state, source_pid)
                        if patterns:
                            seeded = seed_patterns(patterns, target, target_pid)
                            if seeded:
                                summary["actions"].append({
                                    "type": "pattern_transfer",
                                    "source": source_pid,
                                    "target": target_pid,
                                    "patterns_seeded": seeded,
                                })
                except Exception:
                    continue
    except Exception:
        logger.debug("Pattern transfer failed during sleep", exc_info=True)

    # Phase 3: Synaptic Homeostasis
    # Trim file content cache
    if hasattr(state, '_file_cache_order') and hasattr(state, '_file_content_cache'):
        while len(state._file_cache_order) > 10:
            evict = state._file_cache_order.pop(0)
            state._file_content_cache.pop(evict, None)
        summary["actions"].append({"type": "cache_trimmed", "remaining": len(state._file_cache_order)})

    # Trim recent tools list
    if hasattr(state, '_recent_tools'):
        state._recent_tools = state._recent_tools[-15:]

    # Phase 4: Dream State — sandbox simulations during sleep
    # Run during the 1-turn suppression window (SLEEP_DURATION, config.py)
    # Simulates top stale findings and resurrects promising ones.
    # Ordering: chain optimization runs FIRST, then insights are queued in optimized order.
    try:
        from sandbox import SandboxManager, triage_stale_batch
        from models import Insight

        manager = SandboxManager()
        stale_results = triage_stale_batch(
            manager,
            source_project="",
            top_n=5,
            n_iterations=3,
        )

        # Collect resurrected findings (do NOT queue yet — ordering matters)
        resurrected = [r for r in stale_results
                       if r.recommendation == "resurrect" and r.predicted_impact > 0.03]

        # Determine optimal queuing order via sandbox chain optimization
        ordered_resurrected = resurrected  # default: triage order
        if len(resurrected) >= 2:
            try:
                from sandbox_chains import find_optimal_chain
                chain_entries = [
                    {"insight_id": r.insight_id,
                     "mode": r.trajectory.mode if r.trajectory else "insight_miner",
                     "text": f"Stale finding {r.insight_id}",
                     "predicted_impact": r.predicted_impact}
                    for r in resurrected
                ]
                chain_result = find_optimal_chain(
                    project="",
                    stale_entries=chain_entries,
                    n_sim_iters=3,
                )
                if chain_result.optimal_order:
                    # Reorder resurrected list to match optimal chain
                    id_to_result = {r.insight_id: r for r in resurrected}
                    ordered_resurrected = [id_to_result[oid] for oid in chain_result.optimal_order
                                           if oid in id_to_result]
                    # Append any that weren't in the chain result (shouldn't happen, but defensive)
                    seen = set(chain_result.optimal_order)
                    for r in resurrected:
                        if r.insight_id not in seen:
                            ordered_resurrected.append(r)
                    summary["actions"].append({
                        "type": "dream_chain_optimized",
                        "optimal_order": chain_result.optimal_order,
                        "total_quality_delta": round(chain_result.total_quality_delta, 4)
                        if hasattr(chain_result, "total_quality_delta") else None,
                    })
            except Exception:
                logger.debug("Dream chain optimization failed, using triage order", exc_info=True)

        # NOW queue insights in the determined order
        dream_resurrections = 0
        for result in ordered_resurrected:
            state.queue_injection(Insight(
                insight_id=f"dream-{result.insight_id}",
                mode=result.trajectory.mode if result.trajectory else "insight_miner",
                injectable_text=(
                    f"[SENTINEL:DREAM] Stale finding {result.insight_id} shows "
                    f"+{result.predicted_impact:.3f} quality delta in sandbox simulation. "
                    f"Original was deprioritized but simulation suggests value."
                ),
                confidence=min(0.92, 0.7 + result.predicted_impact),
                status="approved",
            ))
            dream_resurrections += 1

        if dream_resurrections:
            summary["actions"].append({
                "type": "dream_resurrections",
                "count": dream_resurrections,
                "total_triaged": len(stale_results),
            })

    except Exception:
        logger.debug("Dream state failed during sleep", exc_info=True)

    return summary
