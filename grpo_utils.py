"""GRPO utility functions — extracted from grpo.py.

Pure functions for weight manipulation, perturbation generation,
phase detection, dormancy analysis, and annealing.
"""

from __future__ import annotations

import math
import random
import statistics

import config


def compute_category_breadth(
    sos,
    session_history: list[dict],
    window: int = 0,
) -> tuple[dict[str, float], dict[str, dict]]:
    """Compute per-category breadth over the last N sessions."""
    if window <= 0:
        window = config.BREADTH_WINDOW
    categories = list(sos.weights.keys())
    recent = session_history[-window:]

    breadth: dict[str, float] = {}
    raw: dict[str, dict] = {}
    for cat in categories:
        injected_sessions = 0
        adopted_sessions = 0
        for session in recent:
            cat_injections = [
                inj for inj in session.get("injections", [])
                if inj.get("category") == cat
            ]
            if cat_injections:
                injected_sessions += 1
                if any(inj.get("adopted") for inj in cat_injections):
                    adopted_sessions += 1
        breadth[cat] = adopted_sessions / injected_sessions if injected_sessions > 0 else 0.5
        raw[cat] = {"injected_sessions": injected_sessions, "adopted_sessions": adopted_sessions}

    return breadth, raw


def normalize_weights(
    weights: dict[str, float],
    bounds: dict[str, tuple[float, float]] | None = None,
) -> dict[str, float]:
    """Normalize weights to sum to 1.0, clamping to weight floor."""
    floors: dict[str, float] = {}
    ceils: dict[str, float] = {}
    for k in weights:
        floors[k] = config.GRPO_WEIGHT_FLOOR
        if bounds and k in bounds:
            floors[k] = max(floors[k], bounds[k][0])
            ceils[k] = bounds[k][1]

    n_keys = len(weights)
    max_iters = max(20, n_keys * 3)
    result = dict(weights)
    for _ in range(max_iters):
        pinned_sum = 0.0
        free_keys: list[str] = []
        for k, v in result.items():
            if v < floors[k]:
                result[k] = floors[k]
                pinned_sum += floors[k]
            elif k in ceils and v > ceils[k]:
                result[k] = ceils[k]
                pinned_sum += ceils[k]
            else:
                free_keys.append(k)
        remaining = 1.0 - pinned_sum
        if not free_keys or remaining <= 0:
            total = sum(result.values())
            if total > 0:
                result = {k: v / total for k, v in result.items()}
            break
        free_total = sum(result[k] for k in free_keys)
        if free_total > 0:
            for k in free_keys:
                result[k] = result[k] / free_total * remaining
        else:
            share = remaining / len(free_keys)
            for k in free_keys:
                result[k] = share
        if all(result[k] >= floors[k] - 1e-9 for k in free_keys):
            break

    for k in result:
        if result[k] < floors[k]:
            result[k] = floors[k]
    total = sum(result.values())
    if total > 0 and abs(total - 1.0) > 1e-9:
        result = {k: v / total for k, v in result.items()}

    return result


def generate_perturbations(
    weights: dict[str, float], n: int = 10, sigma: float = 0.05
) -> list[dict[str, float]]:
    """Generate N Gaussian-perturbed weight vectors, each normalized."""
    perturbations = []
    keys = list(weights.keys())
    for _ in range(n):
        perturbed = {
            k: max(0.01, weights[k] + random.gauss(0, sigma))
            for k in keys
        }
        total = sum(perturbed.values())
        perturbations.append({k: v / total for k, v in perturbed.items()})
    return perturbations


def weight_entropy(weights: dict[str, float]) -> float:
    """Shannon entropy of weight vector."""
    return -sum(w * math.log2(w) for w in weights.values() if w > 0)


def detect_dormancy(sos, threshold_sd: float = 0, window: int = 0) -> bool:
    """Detect if a mode's orbit has converged to a low-ceiling basin."""
    if not threshold_sd:
        threshold_sd = config.DORMANCY_SD_THRESHOLD
    if not window:
        window = config.DORMANCY_WINDOW
    if len(sos.orbit) < window:
        return False
    recent = sos.orbit[-window:]
    return statistics.stdev(recent) < threshold_sd


def anneal_mode(state_manager, mode: str) -> dict:
    """Basin escape for a mode converged to a low ceiling."""
    sos = state_manager.load_sos(mode)
    old_weights = dict(sos.weights)

    categories = list(sos.weights.keys())
    sos.weights = {k: 1.0 / len(categories) for k in categories}
    sos.current_phase = "disrupt"
    sos.phase_start_iteration = sos.iteration
    sos.last_anneal_iteration = sos.iteration

    state_manager.save_sos(sos)

    from models import SentinelEvent
    notification = SentinelEvent(
        event_type="strategy_reset",
        session_id="daemon-annealing",
        payload={
            "mode": mode,
            "reason": "orbit_flatline",
            "action": "weights_reset_to_uniform",
            "phase_forced": "disrupt",
        },
    )
    events_file = state_manager.state_dir / "modes" / mode / "events.jsonl"
    events_file.parent.mkdir(parents=True, exist_ok=True)
    with events_file.open("a") as f:
        f.write(notification.model_dump_json() + "\n")

    return {"mode": mode, "action": "annealed", "old_weights": old_weights}


def diversity_index(weights: dict[str, float]) -> float:
    """Normalized Shannon entropy [0.0, 1.0]. 1.0 = perfectly uniform."""
    n = len(weights)
    if n <= 1:
        return 1.0
    entropy = weight_entropy(weights)
    max_entropy = math.log2(n) if n > 1 else 1.0
    return entropy / max_entropy if max_entropy > 0 else 1.0


_PHASE_CYCLE = ["accumulate", "disrupt", "breakout"]


def detect_phase_transition(
    orbit: list[float],
    current_phase: str,
    iteration: int,
    phase_start_iteration: int = 0,
    max_phase_length: int = 0,
) -> str:
    """Detect organic phase transition from convergence_gap trajectory."""
    if max_phase_length <= 0:
        max_phase_length = config.GRPO_CYCLE_LENGTH

    if len(orbit) < 2:
        return "accumulate"

    gaps = [1.0 - v for v in orbit]
    delta = gaps[-1] - gaps[-2]

    if delta < -0.1:
        return "breakout"
    if delta > 0.15:
        return "disrupt"

    if len(gaps) >= 4:
        recent_deltas = [abs(gaps[-i] - gaps[-i - 1]) for i in range(1, 4)]
        if all(d < 0.03 for d in recent_deltas):
            return "accumulate"

    phase_duration = iteration - phase_start_iteration
    if phase_duration >= max_phase_length and iteration > 0:
        idx = _PHASE_CYCLE.index(current_phase) if current_phase in _PHASE_CYCLE else 0
        return _PHASE_CYCLE[(idx + 1) % 3]

    return current_phase
