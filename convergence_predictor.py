"""Convergence predictor — predictive convergence analysis via sandbox.

Replaces post-hoc tipping detection (grpo_tipping_detector.py) with
predictive detection. Feeds into coordination_dag.py:route() to decide
DIRECT vs LIGHTWEIGHT vs FULL_DAG routing.

Integration: coordination_dag.py:route() at line 49.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass

import config
from sandbox import SandboxManager, simulate_grpo


@dataclass
class ConvergencePrediction:
    mode: str
    current_gap: float
    predicted_gap_n: float
    predicted_orbit: list[float]
    convergence_velocity: float
    phase_prediction: str
    stall_detected: bool
    recommendation: str  # "continue" | "anneal" | "investigate"


def predict_convergence(
    project: str,
    mode: str,
    n_ahead: int = 10,
) -> ConvergencePrediction:
    """Predict convergence gap N iterations ahead via sandbox simulation."""
    manager = SandboxManager()
    sb = manager.create(
        f"convergence-{mode}-predict",
        source_project=project,
        ttl_seconds=300,
    )

    try:
        trajectory = simulate_grpo(sb, mode, n_ahead)
        current_gap = 1.0 - (trajectory.orbit[0] if trajectory.orbit else 0.5)
        predicted_gap = trajectory.convergence_gap
        velocity = (current_gap - predicted_gap) / max(n_ahead, 1)

        stall = False
        if len(trajectory.orbit) >= 5:
            stall = statistics.stdev(trajectory.orbit[-5:]) < config.DORMANCY_SD_THRESHOLD

        if stall:
            recommendation = "anneal"
        elif velocity < 0.001:
            recommendation = "investigate"
        else:
            recommendation = "continue"

        return ConvergencePrediction(
            mode=mode,
            current_gap=current_gap,
            predicted_gap_n=predicted_gap,
            predicted_orbit=trajectory.orbit,
            convergence_velocity=round(velocity, 6),
            phase_prediction=trajectory.phases[-1] if trajectory.phases else "unknown",
            stall_detected=stall,
            recommendation=recommendation,
        )
    finally:
        manager.destroy(sb.name)
