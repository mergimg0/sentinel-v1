"""Cross-Mode Meta-SOS — higher-order optimizer across modes.

Tunes mode priority weights based on adoption/dismissal rates.
Detects mode interference (contradictory injections).
SOS axioms apply at meta level: monotone improvement, bounded step,
constraint preservation.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone

from grpo import normalize_weights, generate_perturbations, compute_category_breadth
from state import StateManager
import config


def extract_injection_category(injectable_text: str, mode_weights: dict[str, float]) -> str | None:
    """Extract the category from injection text by keyword matching against weight names."""
    text_lower = injectable_text.lower()
    for category in mode_weights:
        if category.replace("_", " ") in text_lower or category in text_lower:
            return category
    return None


def _cosine_similarity(v1: dict[str, float], v2: dict[str, float]) -> float:
    """Cosine similarity between two weight-vector dicts.

    Operates only on common keys. Returns 1.0 if keys are disjoint
    (orthogonal modes cannot interfere). Returns 0.0 only if either
    vector is truly empty.
    High similarity (~1.0) = aligned objectives or orthogonal (no conflict).
    Low similarity (<0.5) = potentially contradictory modes.
    """
    if not v1 or not v2:
        return 0.0
    common = set(v1) & set(v2)
    if not common:
        return 1.0  # disjoint weight keys = orthogonal, no interference
    dot = sum(v1[k] * v2[k] for k in common)
    n1 = math.sqrt(sum(v ** 2 for v in v1.values()))
    n2 = math.sqrt(sum(v ** 2 for v in v2.values()))
    if n1 * n2 == 0.0:
        return 0.0
    return dot / (n1 * n2)


def _file_overlap(text1: str, text2: str) -> bool:
    """Detect if two injection texts reference the same file path."""
    import re
    path_pattern = r'[\w./]+\.\w{1,4}(?::\d+)?'
    paths1 = {p.split(":")[0] for p in re.findall(path_pattern, text1)}
    paths2 = {p.split(":")[0] for p in re.findall(path_pattern, text2)}
    # Filter out very short matches (likely not file paths)
    paths1 = {p for p in paths1 if len(p) > 5}
    paths2 = {p for p in paths2 if len(p) > 5}
    return bool(paths1 & paths2)


def _meta_weight_contention(
    mode1: str, mode2: str, meta: "MetaGRPO"
) -> float:
    """Detect contention between modes using meta-weight orbit trajectories.

    If mode1's meta-weight is rising while mode2's is falling (or vice versa)
    over recent iterations, they are competing for delivery priority.
    Returns contention score 0.0 (aligned) to 1.0 (opposing trajectories).
    """
    path = meta.state.state_dir / "meta_orbit.jsonl"
    if not path.exists():
        return 0.0
    entries = []
    for line in path.read_text().strip().split("\n"):
        if not line.strip():
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    if len(entries) < 3:
        return 0.0

    recent = entries[-5:]
    m1_vals = [e.get("weights", {}).get(mode1, 0) for e in recent]
    m2_vals = [e.get("weights", {}).get(mode2, 0) for e in recent]

    if len(m1_vals) < 2 or len(m2_vals) < 2:
        return 0.0

    m1_deltas = [m1_vals[i + 1] - m1_vals[i] for i in range(len(m1_vals) - 1)]
    m2_deltas = [m2_vals[i + 1] - m2_vals[i] for i in range(len(m2_vals) - 1)]

    avg_m1 = sum(m1_deltas) / len(m1_deltas)
    avg_m2 = sum(m2_deltas) / len(m2_deltas)

    # Opposite signs = contention (one rising, other falling)
    if avg_m1 * avg_m2 < 0:
        return min(1.0, abs(avg_m1 - avg_m2) * 10)
    return 0.0


class MetaGRPO:
    """Higher-order optimizer that tunes across modes."""

    def __init__(self, state_manager: StateManager):
        self.state = state_manager

    def load_meta_weights(self) -> dict[str, float]:
        """Load meta-weights from state. Defaults to equal weight per mode."""
        materialized_path = self.state.state_dir / "materialized" / "meta_weights.json"
        if materialized_path.exists():
            try:
                weights = json.loads(materialized_path.read_text())
                if isinstance(weights, dict) and weights:
                    return {str(k): float(v) for k, v in weights.items()}
            except (OSError, TypeError, ValueError, json.JSONDecodeError):
                pass
        path = self.state.state_dir / "meta_weights.json"
        if path.exists():
            return json.loads(path.read_text())
        # Default: equal weight for all GRPO modes
        return {mode: 1.0 / len(config.MODES) for mode in config.MODES}

    def save_meta_weights(self, weights: dict[str, float]) -> None:
        path = self.state.state_dir / "meta_weights.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(weights, indent=2))
        tmp.rename(path)
        for key, value in weights.items():
            self.state._shared_events().write_event(
                "meta_weight_events",
                "meta_weights.save",
                {"weights": weights, "mode": key, "value": value},
                mode=key,
                content_hash=f"meta_weights:{key}:{value}",
                extra={"weight_key": key, "weight_delta": value},
            )

    def load_meta_orbit(self) -> list[float]:
        path = self.state.state_dir / "meta_orbit.jsonl"
        if not path.exists():
            return []
        entries = []
        for line in path.read_text().strip().split("\n"):
            if line.strip():
                try:
                    entries.append(json.loads(line)["evaluator"])
                except (json.JSONDecodeError, KeyError):
                    continue
        return entries

    def record_meta_orbit(self, evaluator: float, weights: dict[str, float]) -> None:
        path = self.state.state_dir / "meta_orbit.jsonl"
        entry = {
            "evaluator": evaluator,
            "weights": weights,
            "ts": datetime.now(timezone.utc).isoformat(),
        }
        with path.open("a") as f:
            f.write(json.dumps(entry) + "\n")
        self.state._shared_events().write_event(
            "meta_weight_events",
            "meta_orbit.record",
            entry,
            extra={"weight_key": "meta_orbit", "weight_delta": evaluator},
        )

    def tune(self, mode_stats: dict[str, dict]) -> dict[str, float]:
        """Run one meta-GRPO cycle.

        mode_stats: per-mode adoption/dismissal stats
        Example: {"prompt_forge": {"adopted": 5, "dismissed": 2, "total": 10}, ...}

        Returns updated meta-weights (mode priorities).
        """
        current = self.load_meta_weights()
        current_score = self._evaluate(current, mode_stats)

        perturbations = generate_perturbations(
            current, n=config.GRPO_PERTURBATIONS, sigma=config.GRPO_SIGMA
        )

        scored = [
            (self._evaluate(p, mode_stats), p) for p in perturbations
        ]
        scored.sort(key=lambda x: x[0], reverse=True)
        best_score, best_weights = scored[0]

        # Meta-SOS Axiom 1: Monotone Improvement
        if best_score <= current_score:
            self.record_meta_orbit(current_score, current)
            return current

        # Blend (Axiom 2: Bounded Step)
        blend = config.GRPO_BLEND_RATIO
        blended = {
            k: (1 - blend) * current[k] + blend * best_weights[k]
            for k in current
        }
        normalized = normalize_weights(blended)

        # Axiom 3: Constraint Preservation (all weights >= floor)
        if not all(v >= config.GRPO_WEIGHT_FLOOR for v in normalized.values()):
            self.record_meta_orbit(current_score, current)
            return current

        # Final monotone check after blending
        final_score = self._evaluate(normalized, mode_stats)
        if final_score < current_score:
            self.record_meta_orbit(current_score, current)
            return current

        self.save_meta_weights(normalized)
        self.record_meta_orbit(final_score, normalized)
        return normalized

    def _evaluate(
        self, weights: dict[str, float], mode_stats: dict[str, dict]
    ) -> float:
        """Evaluate meta-weights with dual-track optimization (Pillar 2).

        Track 1 (Convergent: TE, AS, OT): precision metric.
          quality = adoption_rate * (0.5 + 0.5 * convergence_progress)
        Track 2 (Divergent: IR, IM, PF): generativity metric.
          quality = adoption_density * (0.3 + 0.3 * offspring_roi + 0.4 * diversity)
        """
        if not mode_stats:
            return 0.0

        total = 0.0
        for mode, w in weights.items():
            stats = mode_stats.get(mode, {})
            adopted = stats.get("adopted", 0)
            dismissed = stats.get("dismissed", 0)
            total_insights = adopted + dismissed

            if mode in config.GENERATIVE_MODES:
                # TRACK 2: Divergent — reward generativity
                deliveries = stats.get("deliveries", max(total_insights, 1))
                adoption_density = adopted / max(deliveries, 1)
                offspring_roi = stats.get("offspring_roi", 0.0)
                roi_bonus = min(1.0, offspring_roi / 5.0)
                div_index = stats.get("diversity_index", 0.5)
                quality = adoption_density * (0.3 + 0.3 * roi_bonus + 0.4 * div_index)
            else:
                # TRACK 1: Convergent — reward precision
                if total_insights > 0:
                    adoption_rate = adopted / total_insights
                else:
                    adoption_rate = 0.5
                convergence_gap = stats.get("convergence_gap", 0.5)
                convergence_progress = 1.0 - convergence_gap
                quality = adoption_rate * (0.5 + 0.5 * convergence_progress)

            total += w * quality

        # Pillar 2G: Meta-GRPO resuscitation — external signal when stalled
        # Capped at 0.1 total bonus and fires at most every 3 cycles (AV6 fix)
        meta_orbit = self.load_meta_orbit()
        if len(meta_orbit) >= 5:
            import statistics
            recent_vals = meta_orbit[-5:]
            if statistics.stdev(recent_vals) < 0.02:
                # Cooldown: only fire if last resuscitation was 3+ cycles ago
                last_resuscitation = getattr(self, '_last_resuscitation_iter', 0)
                current_iter = len(meta_orbit)
                if current_iter - last_resuscitation >= 3:
                    self._last_resuscitation_iter = current_iter
                    external_bonus = 0.0
                    for mode, w in weights.items():
                        stats = mode_stats.get(mode, {})
                        roi = stats.get("offspring_roi", 0)
                        deliveries = stats.get("deliveries", 0)
                        adpt = stats.get("adopted", 0)
                        efficiency = adpt / max(deliveries, 1)
                        external = 0.3 * min(1.0, roi / 5.0) + 0.7 * efficiency
                        external_bonus += w * external * 0.2
                    total += min(0.1, external_bonus)  # Hard cap prevents compounding

        return min(1.0, max(0.0, total))

    @staticmethod
    def _content_similarity(text1: str, text2: str) -> float:
        """Weighted token overlap for injection content comparison."""
        import re as _re
        from collections import Counter as _Counter

        _STOP = {"the","a","an","is","it","to","in","on","for","and","or","of","this","that","be","with","as","at","by","from","sentinel","injection","mode","should","could","will","can"}

        if not text1 or not text2:
            return 0.0
        def _tok(text):
            words = _re.findall(r'[\w./:_-]+', text.lower())
            words = [w for w in words if w not in _STOP and len(w) > 2]
            c = _Counter()
            for w in words:
                weight = 3.0 if ('.' in w or '/' in w or '_' in w) else (2.0 if w.isupper() and len(w) > 2 else 1.0)
                c[w] += weight
            return c
        c1, c2 = _tok(text1), _tok(text2)
        if not c1 or not c2:
            return 0.0
        common = set(c1) & set(c2)
        inter = sum(min(c1[k], c2[k]) for k in common)
        union = sum(c1.values()) + sum(c2.values()) - inter
        return inter / union if union > 0 else 0.0

    @staticmethod
    def _detect_action_conflict(text1: str, text2: str) -> float:
        """Detect contradictory prescriptions: same target, opposing verbs."""
        import re as _re
        def _extract_actions(text, verbs):
            return _re.findall(rf'(?:{"|".join(verbs)})\s+(.{{5,40}}?)(?:\.|\\n|$)', text.lower())

        add_verbs = ["add", "create", "implement", "insert", "include", "enable"]
        rm_verbs = ["remove", "delete", "strip", "drop", "eliminate", "disable"]

        for t1_verbs, t2_verbs, t1, t2 in [
            (add_verbs, rm_verbs, text1, text2),
            (add_verbs, rm_verbs, text2, text1),
        ]:
            adds = _extract_actions(t1, t1_verbs)
            removes = _extract_actions(t2, t2_verbs)
            for a in adds:
                a_words = set(a.split())
                for r in removes:
                    r_words = set(r.split())
                    overlap = len(a_words & r_words) / max(len(a_words | r_words), 1)
                    if overlap >= 0.4:
                        return min(1.0, overlap * 1.5)
        return 0.0

    def detect_interference(
        self, recent_injections: list[dict]
    ) -> list[dict]:
        """Detect contradictory injections from different modes.

        Returns list of interference pairs with details.
        Includes cosine similarity between mode weight vectors — low similarity
        (< 0.5) indicates the modes are optimizing for different objectives and
        their injections are likely contradictory.
        """
        interferences = []

        # Group injections by turn, unpacking aggregate injection_delivered events
        by_turn: dict[int, list[dict]] = {}
        for event in recent_injections:
            turn = event.get("turn", 0)
            # Handle both formats: inline (has top-level "mode") and event-log (has "selected" list)
            if "selected" in event:
                for sel in event["selected"]:
                    by_turn.setdefault(turn, []).append({
                        "turn": turn,
                        "mode": sel.get("mode", ""),
                        "injectable_text": sel.get("text", ""),
                    })
            elif "mode" in event:
                by_turn.setdefault(turn, []).append(event)

        # Check for same-turn injections from different modes
        for turn, injections in by_turn.items():
            if len(injections) <= 1:
                continue
            modes_involved = list(set(inj.get("mode", "") for inj in injections))
            if len(modes_involved) > 1:
                # Compute pairwise cosine similarity between mode weight vectors
                mode_weights: dict[str, dict[str, float]] = {}
                for mode in modes_involved:
                    try:
                        sos = self.state.load_sos(mode)
                        mode_weights[mode] = sos.weights
                    except Exception:
                        mode_weights[mode] = {}

                # Check all pairs for file-path overlap (content-based interference)
                pairs = []
                for i, m1 in enumerate(modes_involved):
                    for m2 in modes_involved[i + 1:]:
                        # Get injection texts for these two modes
                        m1_texts = [inj.get("injectable_text", "") for inj in injections if inj.get("mode") == m1]
                        m2_texts = [inj.get("injectable_text", "") for inj in injections if inj.get("mode") == m2]
                        overlap = _file_overlap(
                            " ".join(m1_texts),
                            " ".join(m2_texts),
                        )
                        contention = _meta_weight_contention(m1, m2, self)
                        content_sim = self._content_similarity(
                            " ".join(m1_texts), " ".join(m2_texts)
                        )
                        action_conflict = self._detect_action_conflict(
                            " ".join(m1_texts), " ".join(m2_texts)
                        )
                        # Interference = high content overlap + opposing actions
                        cooperative = content_sim > 0.6 and action_conflict < 0.3
                        if (content_sim > 0.6 or overlap) and action_conflict > 0.3:
                            score = action_conflict
                        elif overlap and contention > 0.5:
                            score = contention
                        else:
                            score = 0.0

                        pairs.append({
                            "modes": [m1, m2],
                            "content_similarity": round(content_sim, 4),
                            "action_conflict": round(action_conflict, 4),
                            "contention": round(score, 4),
                            "file_overlap": overlap,
                            "cooperative": cooperative,
                        })

                flagged_pairs = [p for p in pairs if p["contention"] > 0.5]
                if flagged_pairs:
                    interferences.append({
                        "turn": turn,
                        "modes": modes_involved,
                        "injections": [inj.get("injectable_text", "")[:100] for inj in injections],
                        "pairs": flagged_pairs,
                        "recommendation": "Review — potential content conflict",
                    })

        return interferences

    def get_injection_priority(self, mode: str, category: str | None = None) -> float:
        """Get injection priority, weighted by category breadth."""
        weights = self.load_meta_weights()
        base_priority = weights.get(mode, 1.0 / len(config.MODES))

        if category is None:
            return base_priority

        sos = self.state.load_sos(mode)
        breadth = sos.category_breadth.get(category, 0.5)

        if breadth < config.BREADTH_FRAGILE:
            return base_priority * 0.5
        elif breadth > config.BREADTH_LEARNED:
            return base_priority * 1.1
        return base_priority
