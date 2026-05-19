"""ForgeStream Meta-GRPO² — second-order optimization over meeting parameters.

Extracted from daemon_forgestream_api.py (OT ID4: file size discipline).
Enhanced with acceleration signal, trajectory variance, and adaptive trigger.
"""

from __future__ import annotations

import json
import logging

import config
from injection_helpers import append_capped

logger = logging.getLogger("sentinel")


def run_forgestream_meta_grpo(state, e_meso: float, meeting_count: int) -> None:
    """Run one Meta-GRPO² cycle over ForgeStream meta-parameters.

    Reward signal: rate of E(π) improvement from forgestream_meetings.jsonl.
    Output: forgestream_meta_params.json for ForgeStream to read on next startup.
    """
    meetings_path = state.state_dir / "forgestream_meetings.jsonl"
    if not meetings_path.exists():
        return

    meetings = []
    for line in meetings_path.read_text().splitlines():
        try:
            meetings.append(json.loads(line))
        except (ValueError, json.JSONDecodeError):
            continue

    if len(meetings) < config.FORGESTREAM_META_TRIGGER_MEETINGS:
        return

    recent = meetings[-config.FORGESTREAM_META_TRIGGER_MEETINGS:]
    e_values = [m.get("e_meso", 0) for m in recent]
    if len(e_values) < 2:
        return

    improvement_rate = (e_values[-1] - e_values[0]) / max(len(e_values) - 1, 1)
    reward = max(0.0, min(1.0, 0.5 + improvement_rate * 5))

    mode_dir = state.state_dir / "modes" / config.FORGESTREAM_META_MODE
    mode_dir.mkdir(parents=True, exist_ok=True)

    sos = state.load_sos(config.FORGESTREAM_META_MODE)
    if not sos.weights:
        sos.weights = dict(config.MODE_DEFAULTS.get(config.FORGESTREAM_META_MODE, {}))
        sos.mode = config.FORGESTREAM_META_MODE

    current = sos.weights

    from grpo import generate_perturbations, normalize_weights

    sigma = 0.05
    perturbations = generate_perturbations(current, n=10, sigma=sigma)

    def score_perturbation(p: dict) -> float:
        stall_bonus = p.get("evaluator_sigma", 0.2) * (1 - reward) * 0.3
        convergence_bonus = p.get("meeting_count_trust", 0.2) * reward * 0.3

        # Novelty 2A: Second derivative — acceleration of improvement
        accel_signal = 0.0
        if len(e_values) >= 3:
            mid = len(e_values) // 2
            rate_first = (e_values[mid] - e_values[0]) / max(mid, 1)
            rate_second = (e_values[-1] - e_values[mid]) / max(len(e_values) - mid - 1, 1)
            acceleration = rate_second - rate_first
            # OT PV3: clamp to [0, 0.2] — positive only, no deceleration penalty
            accel_signal = max(0.0, min(0.2, acceleration * config.FORGESTREAM_ACCEL_MULTIPLIER))

        # Novelty 2A: Trajectory variance (smooth > noisy)
        smoothness_bonus = 0.0
        if len(e_values) >= 3:
            mean_e = sum(e_values) / len(e_values)
            variance = sum((e - mean_e) ** 2 for e in e_values) / len(e_values)
            smoothness_bonus = max(0, 0.1 * (1 - min(1, variance * config.FORGESTREAM_VARIANCE_MULTIPLIER)))

        return reward + stall_bonus + convergence_bonus + accel_signal + smoothness_bonus

    scored = [(score_perturbation(p), p) for p in perturbations]
    scored.sort(key=lambda x: x[0], reverse=True)
    best_score, best_weights = scored[0]

    current_score = score_perturbation(current)
    if best_score <= current_score:
        sos.orbit.append(current_score)
        sos.iteration += 1
        sos.convergence_gap = 1.0 - current_score
        state.save_sos(sos)
        return

    blend = config.GRPO_BLEND_RATIO
    blended = {k: (1 - blend) * current[k] + blend * best_weights[k] for k in current}
    normalized = normalize_weights(blended)

    sos.weights = normalized
    sos.orbit.append(best_score)
    sos.iteration += 1
    sos.convergence_gap = 1.0 - best_score
    state.save_sos(sos)

    # Compute acceleration for output
    acceleration = 0.0
    if len(e_values) >= 3:
        mid = len(e_values) // 2
        rate_first = (e_values[mid] - e_values[0]) / max(mid, 1)
        rate_second = (e_values[-1] - e_values[mid]) / max(len(e_values) - mid - 1, 1)
        acceleration = rate_second - rate_first

    # Trajectory smoothness
    smoothness = 0.0
    if len(e_values) >= 3:
        mean_e = sum(e_values) / len(e_values)
        variance = sum((e - mean_e) ** 2 for e in e_values) / len(e_values)
        smoothness = round(1 - min(1, variance * config.FORGESTREAM_VARIANCE_MULTIPLIER), 4)

    meta_params = {
        "evaluator_sigma": normalized.get("evaluator_sigma", 0.05),
        "rapport_target_bias": normalized.get("rapport_target_bias", 0.5),
        "config_sensitivity": normalized.get("config_sensitivity", 0.5),
        "prompt_exploration": normalized.get("prompt_exploration", 0.5),
        "meeting_count_trust": normalized.get("meeting_count_trust", 0.5),
        "meta_iteration": sos.iteration,
        "meta_reward": round(reward, 4),
        "improvement_rate": round(improvement_rate, 6),
        "acceleration": round(acceleration, 6),
        "smoothness": smoothness,
        "e_trajectory": [round(e, 4) for e in e_values],
    }

    meta_path = state.state_dir / "forgestream_meta_params.json"
    meta_path.write_text(json.dumps(meta_params, indent=2))

    logger.info(
        "ForgeStream meta-GRPO: iteration=%d reward=%.3f improvement=%.4f accel=%.4f",
        sos.iteration, reward, improvement_rate, acceleration,
    )


def get_meta_grpo_state(state) -> dict:
    """Return Meta-GRPO² state for observability (Novelty 2B endpoint)."""
    sos = state.load_sos(config.FORGESTREAM_META_MODE)
    meta_path = state.state_dir / "forgestream_meta_params.json"

    params = {}
    if meta_path.exists():
        try:
            params = json.loads(meta_path.read_text())
        except (ValueError, json.JSONDecodeError):
            pass

    return {
        "weights": sos.weights,
        "iteration": sos.iteration,
        "convergence_gap": sos.convergence_gap,
        "orbit": sos.orbit[-20:] if sos.orbit else [],
        "improvement_rate": params.get("improvement_rate", 0),
        "acceleration": params.get("acceleration", 0),
        "smoothness": params.get("smoothness", 0),
        "e_trajectory": params.get("e_trajectory", []),
        "meta_reward": params.get("meta_reward", 0),
    }


def should_trigger_meta_grpo(state, meeting_count: int) -> bool:
    """Adaptive trigger frequency (Novelty 2C).

    If improvement is accelerating: trigger more frequently (min 3).
    If converging smoothly: trigger less frequently (max 10).
    """
    meta_path = state.state_dir / "forgestream_meta_params.json"
    trigger_interval = config.FORGESTREAM_META_TRIGGER_MEETINGS

    if meta_path.exists():
        try:
            params = json.loads(meta_path.read_text())
            accel = params.get("acceleration", 0)
            if accel > 0.01:
                trigger_interval = config.FORGESTREAM_META_MIN_TRIGGER
            elif accel < -0.01:
                trigger_interval = config.FORGESTREAM_META_MAX_TRIGGER
        except (ValueError, json.JSONDecodeError):
            pass

    return meeting_count > 0 and meeting_count % trigger_interval == 0
