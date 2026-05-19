"""GRPO engine with SOS axiom verification.

Ported from forgestream/governor/improvement.py WeightTuner.
Each mode is a Sacred Object System (Gashi, 2026):
- Monotone Improvement: E(delta(pi)) >= E(pi)
- Bounded Step: d(delta(pi), pi) <= Delta
- Constraint Preservation: C(pi) ==> C(delta(pi))
Convergence follows as a free theorem (Theorem 2.5).

Utility functions live in grpo_utils.py for independent testing.
"""

from __future__ import annotations

import asyncio
import math
import random
from typing import TYPE_CHECKING

import config
from grpo_utils import (  # noqa: F401 — re-exported for backward compatibility
    compute_category_breadth,
    normalize_weights,
    generate_perturbations,
    weight_entropy as _weight_entropy,
    detect_dormancy,
    anneal_mode,
    diversity_index,
    detect_phase_transition,
)

if TYPE_CHECKING:
    from models import Interaction
    from state import StateManager


class SentinelGRPO:
    """GRPO engine for all Sentinel modes."""

    def __init__(self, state_manager: StateManager, neural_scorer=None):
        self.state_manager = state_manager
        self.neural_scorer = neural_scorer
        self._mode_locks: dict[str, asyncio.Lock] = {}

    def _get_lock(self, mode: str) -> asyncio.Lock:
        """Get or create a per-mode lock to serialize tune() calls."""
        if mode not in self._mode_locks:
            self._mode_locks[mode] = asyncio.Lock()
        return self._mode_locks[mode]

    def _get_sigma(self, sos) -> float:
        """Return sigma based on organic phase detection."""
        prev_phase = sos.current_phase or "accumulate"
        phase = detect_phase_transition(
            orbit=sos.orbit,
            current_phase=prev_phase,
            iteration=sos.iteration,
            phase_start_iteration=sos.phase_start_iteration,
        )
        if phase != prev_phase:
            sos.phase_start_iteration = sos.iteration
        sos.current_phase = phase
        base_sigma = {
            "accumulate": config.GRPO_SIGMA_ACCUMULATE,
            "disrupt": config.GRPO_SIGMA_DISRUPT,
            "breakout": config.GRPO_SIGMA_BREAKOUT,
        }[phase]
        # Maturity scaling: convergence-based (not iteration-based)
        gap = sos.convergence_gap
        if gap < 0.2:
            base_sigma *= 0.15  # Nearly converged — very fine tuning
        elif gap < 0.35:
            base_sigma *= 0.35  # Making progress — moderate exploration
        elif gap < 0.45:
            base_sigma *= 0.6   # Still learning — allow exploration
        # gap >= 0.45: full sigma — far from convergence
        return max(0.003, base_sigma)  # Floor: minimum exploration

    @staticmethod
    def _cap_orbit(sos) -> None:
        """Keep orbit array within max length, dropping oldest entries."""
        max_len = config.GRPO_MAX_ORBIT_LENGTH
        if len(sos.orbit) > max_len:
            sos.orbit = sos.orbit[-max_len:]

    async def tune_async(self, mode: str, interactions: list[Interaction],
                         blend_override: float | None = None,
                         sigma_override: float | None = None) -> dict[str, float]:
        """Async-safe wrapper for tune() with per-mode locking.

        tune() calls neural_scorer.score_interactions(), which currently uses
        synchronous httpx.post with a 10s timeout. Running it directly on the
        event-loop thread blocks every other coroutine for the duration.
        Push it into a worker thread; the per-mode async lock still serializes
        per-mode access at the coroutine level.
        """
        async with self._get_lock(mode):
            return await asyncio.to_thread(
                self.tune, mode, interactions,
                blend_override=blend_override,
                sigma_override=sigma_override,
            )

    def tune(self, mode: str, interactions: list[Interaction],
             blend_override: float | None = None,
             sigma_override: float | None = None) -> dict[str, float]:
        """Run one GRPO cycle for a mode. Returns updated weights.

        SOS axioms are enforced:
        1. Monotone Improvement — reject if no improvement
        2. Bounded Step — 70/30 blend caps distance
        3. Constraint Preservation — all weights positive, sum to 1

        For concurrent safety, call tune_async() instead from async contexts.

        Optional overrides (used by learning mode for faster adaptation):
        - blend_override: replaces GRPO_BLEND_RATIO (e.g. 0.4 for faster adoption)
        - sigma_override: replaces oscillating sigma (e.g. 0.03 for learning)
        """
        # ot-fs-001 + G10: Accept hooks and autonomous signals, exclude forgestream.
        # ForgeStream has different reward semantics; autonomous signals use the same
        # adoption/dismissal framework as hooks and are safe for GRPO training.
        GRPO_ACCEPTED_SOURCES = {"hooks", "autonomous"}
        scored_interactions = [i for i in interactions if i.source_system in GRPO_ACCEPTED_SOURCES]
        if not scored_interactions:
            scored_interactions = interactions  # fallback: old data without source_system

        sos = self.state_manager.load_sos(mode)
        current = sos.weights
        current_score = self._evaluate(mode, current, scored_interactions)

        # Load per-weight bounds: SOS state overrides, config defaults as fallback
        bounds = dict(sos.weight_bounds)
        for k, v in config.MODE_WEIGHT_BOUNDS.get(mode, {}).items():
            if k not in bounds:
                bounds[k] = v

        sigma = sigma_override if sigma_override is not None else self._get_sigma(sos)
        perturbations = generate_perturbations(
            current, n=config.GRPO_PERTURBATIONS, sigma=sigma
        )

        scored = [
            (self._evaluate(mode, p, scored_interactions), p) for p in perturbations
        ]
        scored.sort(key=lambda x: x[0], reverse=True)
        best_score, best_weights = scored[0]

        # SOS Axiom 1: Monotone Improvement gate
        if best_score <= current_score:
            # Creative modes: accept updates that improve diversity even if raw score stagnates
            if mode in config.CREATIVE_MODES:
                best_div = diversity_index(best_weights)
                current_div = diversity_index(current)
                # Diversity gate: accept diversity improvement BUT only if quality
                # doesn't regress more than 15% (prevents uniform-weight exploit AV1)
                if best_div > current_div + 0.02 and best_score >= current_score * 0.85:
                    pass  # Allow — diversity improvement with quality floor
                else:
                    sos.orbit.append(current_score)
                    sos.iteration += 1
                    sos.convergence_gap = 1.0 - current_score
                    self._cap_orbit(sos)
                    self.state_manager.save_sos(sos)
                    self.state_manager.record_orbit(mode, current_score, current)
                    return current
            else:
                sos.orbit.append(current_score)
                sos.iteration += 1
                sos.convergence_gap = 1.0 - current_score
                self._cap_orbit(sos)
                self.state_manager.save_sos(sos)
                self.state_manager.record_orbit(mode, current_score, current)
                return current

        # Blend 70/30 (SOS Axiom 2: Bounded Step)
        blend = blend_override if blend_override is not None else config.GRPO_BLEND_RATIO
        blended = {
            k: (1 - blend) * current[k] + blend * best_weights[k]
            for k in current
        }
        normalized = normalize_weights(blended, bounds=bounds)

        # Entropy guard: prevent over-specialization for extraction modes
        if "extraction_threshold" in normalized:
            entropy = _weight_entropy(normalized)
            max_entropy = math.log2(len(normalized)) if len(normalized) > 1 else 1.0
            entropy_ratio = entropy / max_entropy if max_entropy > 0 else 1.0
            if entropy_ratio < 0.4:
                normalized["extraction_threshold"] = min(
                    0.3, normalized["extraction_threshold"] + 0.02
                )
                normalized = normalize_weights(normalized, bounds=bounds)

        # SOS Axiom 3: Constraint Preservation
        if not self._check_constraints(normalized, bounds=bounds):
            sos.orbit.append(current_score)
            sos.iteration += 1
            self._cap_orbit(sos)
            self.state_manager.save_sos(sos)
            self.state_manager.record_orbit(mode, current_score, current)
            return current

        # Final Monotone Improvement check after blending
        final_score = self._evaluate(mode, normalized, scored_interactions)
        if final_score < current_score:
            sos.orbit.append(current_score)
            sos.iteration += 1
            self._cap_orbit(sos)
            self.state_manager.save_sos(sos)
            self.state_manager.record_orbit(mode, current_score, current)
            return current

        # Accept update
        sos.weights = normalized
        sos.orbit.append(final_score)
        sos.iteration += 1
        sos.convergence_gap = 1.0 - final_score
        if mode in config.CREATIVE_MODES:
            sos.diversity_index = diversity_index(normalized)

        # Track extraction accept rate
        adopted_count = sum(len(i.insights_adopted) for i in scored_interactions)
        dismissed_count = sum(len(i.insights_dismissed) for i in scored_interactions)
        total_insights = adopted_count + dismissed_count
        if total_insights > 0:
            sos.extraction_accept_rate = adopted_count / total_insights

        # Update category breadth from session history (Spec 03)
        try:
            history = self.state_manager.read_session_breadth(mode)
            if history:
                breadth, raw = compute_category_breadth(sos, history)
                sos.category_breadth = breadth
                sos.category_breadth_raw = raw
        except Exception:
            pass  # breadth is best-effort

        self._cap_orbit(sos)
        self.state_manager.save_sos(sos)
        self.state_manager.record_orbit(mode, final_score, normalized)
        return normalized

    def _evaluate(
        self, mode: str, weights: dict[str, float], interactions: list[Interaction]
    ) -> float:
        """Evaluate a weight vector against interaction history.

        Uses the continuous response_quality score (0.0-1.0) from scoring.py
        when available, falling back to binary signals for unscored interactions.
        Result bounded in [0, 1].
        """
        if not interactions:
            return 0.0

        # Neural scorer with graduated cutover (Gap 7)
        if self.neural_scorer is not None and self.neural_scorer.available:
            try:
                from neural_cutover import NeuralCutoverManager
                cutover = NeuralCutoverManager()

                if cutover.state.phase.value == "shadow":
                    # Phase 1: compute both, use heuristic, log comparison
                    raw = self._heuristic_score(interactions, mode, weights)
                    try:
                        neural_result = self.neural_scorer.score_interactions(interactions, mode)
                        if neural_result.source == "neural" and neural_result.scores:
                            neural_score = sum(neural_result.scores) / len(neural_result.scores)
                            cutover.record_shadow_comparison(neural_score, raw)
                    except Exception:
                        pass
                elif cutover.state.use_neural_this_iteration():
                    # Phase 2 (AB test 50/50) or Phase 3 (primary)
                    try:
                        result = self.neural_scorer.score_interactions(interactions, mode)
                        if result.source == "neural" and len(result.scores) == len(interactions):
                            raw = sum(result.scores) / len(result.scores)
                        else:
                            raw = self._heuristic_score(interactions, mode, weights)
                    except Exception:
                        raw = self._heuristic_score(interactions, mode, weights)
                else:
                    raw = self._heuristic_score(interactions, mode, weights)
            except ImportError:
                # neural_cutover not available — use existing logic
                try:
                    result = self.neural_scorer.score_interactions(interactions, mode)
                    if result.source == "neural" and len(result.scores) == len(interactions):
                        raw = sum(result.scores) / len(result.scores)
                    else:
                        raw = self._heuristic_score(interactions, mode, weights)
                except Exception:
                    raw = self._heuristic_score(interactions, mode, weights)
        else:
            raw = self._heuristic_score(interactions, mode, weights)

        # Context library boost: high-confidence adopted entries boost their category
        ctx_bonus = 0.0
        try:
            entries = self.state_manager.read_context_library(mode)
            for entry in entries:
                if entry.confidence >= 0.8 and "adopted" in entry.tags:
                    # Boost the weight category this entry relates to
                    for tag in entry.tags:
                        if tag in weights and tag != "adopted":
                            ctx_bonus += weights[tag] * 0.05
        except Exception:
            pass  # Context library may not exist yet

        return min(1.0, max(0.0, raw + ctx_bonus))

    def _heuristic_score(self, interactions: list[Interaction], mode: str = "",
                         weights: dict[str, float] | None = None) -> float:
        """Compute decay-weighted score from heuristic signals.

        When mode is set, only count adoptions/dismissals attributed to that mode.
        Applies 10x dismissal penalty for extraction-sensitive modes (insight_miner).
        Exponential decay: recent interactions weight more (lambda from config).
        """
        total_score = 0.0
        total_weight = 0.0
        is_extraction_mode = mode in ("insight_miner",)
        n = len(interactions)

        for idx, interaction in enumerate(interactions):
            if interaction.response_quality is not None:
                turn_score = interaction.response_quality
            else:
                turn_score = 0.5
                if interaction.task_completed:
                    turn_score = 0.8
                if interaction.user_correction:
                    turn_score = 0.2
            # Direct adoptions (mode delivered this injection)
            # Filter out forgestream-sourced adoption signals to prevent GRPO contamination
            adopted = [a for a in interaction.insights_adopted
                       if (not mode or a.get("mode") == mode)
                       and a.get("source") != "forgestream_meeting_quality"]
            # Assist adoptions (mode originated but another mode delivered)
            assists = [a for a in interaction.insights_adopted
                       if mode and a.get("origin_mode") == mode and a.get("mode") != mode
                       and a.get("source") != "forgestream_meeting_quality"]
            dismissed = [d for d in interaction.insights_dismissed if not mode or d.get("mode") == mode]
            if adopted:
                explicit_count = sum(1 for a in adopted if a.get("explicit"))
                heuristic_count = len(adopted) - explicit_count
                turn_score = min(1.0, turn_score + 0.3 * explicit_count + 0.1 * heuristic_count)
            if assists:
                explicit_assists = sum(1 for a in assists if a.get("explicit"))
                heuristic_assists = len(assists) - explicit_assists
                turn_score = min(1.0, turn_score + 0.15 * explicit_assists + 0.05 * heuristic_assists)
            # Cascade completion bonus: all siblings adopted = coordinated success
            if adopted and mode:
                for a in adopted:
                    parent = a.get("parent_id", "")
                    if parent and parent.startswith("cascade-"):
                        has_dismissed_sibling = any(
                            d.get("parent_id") == parent
                            for other in interactions
                            for d in other.insights_dismissed
                        )
                        if not has_dismissed_sibling:
                            turn_score = min(1.0, turn_score + 0.1)
            if dismissed:
                explicit_count = sum(1 for d in dismissed if d.get("explicit"))
                heuristic_count = len(dismissed) - explicit_count
                penalty = 0.15 * explicit_count + 0.05 * heuristic_count
                if is_extraction_mode:
                    penalty *= 10.0
                penalty = min(0.5, penalty)
                turn_score = max(0.0, turn_score - penalty)

            # Outcome delta: delayed but more accurate signal than immediate adoption (obs6)
            if hasattr(interaction, 'outcome_delta') and interaction.outcome_delta is not None:
                outcome_bonus = interaction.outcome_delta * 0.3
                turn_score = max(0.0, min(1.0, turn_score + outcome_bonus))

            # Post-implementation grace period: if recent turns had heavy injection
            # delivery (batch execution), dampen regression penalties for the next 3 turns.
            # After a big batch, quality dips are expected (user reviewing, not producing).
            if idx >= 3:
                recent_delivery_count = sum(
                    len(interactions[j].injections_delivered)
                    for j in range(max(0, idx - 3), idx)
                    if hasattr(interactions[j], 'injections_delivered')
                )
                if recent_delivery_count >= 6 and turn_score < 0.5:
                    turn_score = 0.5 + (turn_score - 0.5) * 0.5  # Halve the regression

            # Exponential decay: recent interactions weight more
            decay_weight = math.exp(-config.GRPO_DECAY_LAMBDA * (n - 1 - idx))
            total_score += turn_score * decay_weight
            total_weight += decay_weight

        raw_score = total_score / total_weight if total_weight > 0 else 0.0

        # Weight-aware category scoring: gives GRPO per-weight gradient signal.
        # Without this, _evaluate returns the same score for all weight vectors,
        # making GRPO hill-climb on ~0.002 of noise. (OT-verified 2026-04-14)
        if weights and mode:
            from meta_grpo import extract_injection_category
            cat_adopted: dict[str, int] = {}
            cat_total: dict[str, int] = {}
            for interaction in interactions:
                for a in interaction.insights_adopted:
                    if a.get("mode") == mode:
                        cat = a.get("category") or extract_injection_category(
                            a.get("text", ""), weights) or ""
                        if cat in weights:
                            cat_adopted[cat] = cat_adopted.get(cat, 0) + 1
                            cat_total[cat] = cat_total.get(cat, 0) + 1
                for d in interaction.insights_dismissed:
                    if d.get("mode") == mode:
                        cat = d.get("category") or extract_injection_category(
                            d.get("text", ""), weights) or ""
                        if cat in weights:
                            cat_total[cat] = cat_total.get(cat, 0) + 1
            if cat_total:
                weighted_quality = sum(
                    weights.get(cat, 0) * (cat_adopted.get(cat, 0) / cat_total[cat])
                    for cat in cat_total
                )
                uncovered = sum(w for k, w in weights.items() if k not in cat_total)
                weighted_quality += uncovered * 0.5  # neutral for unobserved
                # OT AMENDMENT: phase-in blend — start conservative (0.85/0.15)
                # to avoid evaluator step-change breaking SOS orbit continuity.
                raw_score = 0.85 * raw_score + 0.15 * weighted_quality

        # --- Per-mode evaluator adjustments (evaluator divorce) ---
        # Operational modes (OT, AS, TE): immediate turn-quality is correct.
        # Creative modes: overlay mode-specific signals that the shared
        # evaluator cannot capture (longer timescales, indirect influence).
        if mode == "idea_reactor":
            # IR value manifests via cascades, not direct delivery.
            # Blend genealogy ROI into score so GRPO can optimize for cascade quality.
            try:
                from state_metrics import compute_genealogy_roi
                roi = compute_genealogy_roi(self.state_manager).get(mode, {}).get("roi", 0.0)
                roi_signal = min(1.0, roi / 50.0)  # 50x ROI → 1.0
                raw_score = 0.4 * raw_score + 0.6 * roi_signal  # ROI-dominant
            except Exception:
                pass
        elif mode == "prompt_forge":
            # PF value = prompt improvement carry-forward across tasks.
            # Extend outcome_delta weight for PF specifically.
            outcome_deltas = [
                i.outcome_delta for i in interactions
                if hasattr(i, 'outcome_delta') and i.outcome_delta is not None
                and any(a.get("mode") == "prompt_forge" for a in i.insights_adopted)
            ]
            if outcome_deltas:
                avg_delta = sum(outcome_deltas) / len(outcome_deltas)
                raw_score = 0.6 * raw_score + 0.4 * min(1.0, 0.5 + avg_delta)

        # SNR weighting: modes operating on low-SNR events get a small boost
        if mode:
            try:
                from state_metrics import compute_mode_snr
                snr = compute_mode_snr(self.state_manager, mode)
                if snr < 0.1:
                    raw_score = min(1.0, raw_score * 1.1)
            except Exception:
                pass

        # --- Phase-aware weight modulation (TBC S4) ---
        if getattr(config, "PHASE_CLASSIFIER_ENABLED", True):
            try:
                phase_path = self.state_manager.state_dir / "current_phase.json"
                if phase_path.exists():
                    import json as _json
                    phase_data = _json.loads(phase_path.read_text())
                    phase_name = phase_data.get("phase", "")
                    from phase_classifier import PHASE_MODULATIONS
                    if phase_name in PHASE_MODULATIONS and mode in PHASE_MODULATIONS[phase_name]:
                        raw_score *= PHASE_MODULATIONS[phase_name][mode]
                        raw_score = max(0.0, min(1.0, raw_score))
            except Exception:
                pass  # Phase modulation is advisory

        return min(1.0, max(0.0, raw_score))

    def _check_constraints(
        self, weights: dict[str, float], bounds: dict[str, tuple[float, float]] | None = None
    ) -> bool:
        """SOS Constraint predicate: weights positive, sum to 1, above floor.

        The weight floor (default 0.05) prevents any category from being
        optimized to near-zero, which would create a dead feedback loop.
        Per-weight bounds (from SOS state or config) are checked when provided.
        """
        if abs(sum(weights.values()) - 1.0) > 1e-6:
            return False
        for k, v in weights.items():
            floor = config.GRPO_WEIGHT_FLOOR
            if bounds and k in bounds:
                floor = max(floor, bounds[k][0])
                if v > bounds[k][1] + 1e-9:
                    return False
            if v < floor - 1e-9:
                return False
        return True

    def _research_heuristic_score(
        self, mode: str, weights: dict[str, float], research_metrics: dict
    ) -> float:
        """R6: Research-specific heuristic scorer for cold-start bypass.

        Uses document quality heuristics instead of adoption/dismissal signals:
        - avg_word_count: substantive content (target: 5000)
        - avg_source_count: citation density (target: 20)
        - avg_cross_ref_count: corpus integration (target: 8)
        - gap_completion_rate: fraction of gaps filled
        - citation_graph_density: edges per node in knowledge graph

        Called when a project has <RESEARCH_COLD_START_THRESHOLD interactions.
        """
        word_score = min(1.0, research_metrics.get("avg_word_count", 0) / 5000)
        source_score = min(1.0, research_metrics.get("avg_source_count", 0) / 20)
        xref_score = min(1.0, research_metrics.get("avg_cross_ref_count", 0) / 8)
        gap_rate = research_metrics.get("gap_completion_rate", 0.0)
        graph_density = min(1.0, research_metrics.get("citation_graph_density", 0.0) / 3.0)

        # Map research metrics to weight categories
        category_map = {
            "decisions": gap_rate,
            "solutions": word_score,
            "failures": 1.0 - gap_rate,
            "patterns": xref_score,
            "extraction_threshold": source_score,
            "novelty_bias": graph_density,
        }

        score = 0.0
        for category, metric_value in category_map.items():
            weight = weights.get(category, 0.0)
            score += weight * metric_value

        return min(1.0, max(0.0, score))
