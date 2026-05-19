"""Evaluator Bridge — connects sandbox trajectories to neural training pipeline.

Each sandbox trajectory is a training episode. Labels come from comparing
quality trajectories against a baseline score.

Integration:
- Called after simulate_grpo() or simulate_injection() in sandbox.py
- Feeds into neural_training_pipeline.py:record_training_example()
"""

from __future__ import annotations

from sandbox import GRPOTrajectory
from neural_training_pipeline import NeuralTrainingPipeline
import config


class EvaluatorBridge:
    """Convert sandbox trajectories into neural training examples."""

    def __init__(self, state_dir=None):
        self.pipeline = NeuralTrainingPipeline(state_dir or config.STATE_DIR)

    def trajectory_to_examples(
        self,
        trajectory: GRPOTrajectory,
        baseline_score: float = 0.5,
        injection_text: str = "",
        context: str = "",
    ) -> int:
        """Convert a sandbox trajectory into neural training examples.

        Each orbit point becomes one example.
        adopted = orbit[i] > baseline_score
        """
        recorded = 0
        for i, score in enumerate(trajectory.orbit):
            self.pipeline.record_training_example(
                injection_text=injection_text or f"GRPO iter {i} for {trajectory.mode}",
                mode=trajectory.mode,
                category=trajectory.phases[i] if i < len(trajectory.phases) else "unknown",
                context_prompt=context or f"Sandbox trajectory, gap={trajectory.convergence_gap:.3f}",
                adopted=score > baseline_score,
                response_quality=score,
                explicit=False,
            )
            recorded += 1
        return recorded

    def injection_impact_to_examples(
        self,
        impact,  # InjectionImpact
        injection_text: str = "",
    ) -> int:
        """Convert an InjectionImpact into training examples."""
        recorded = 0
        if impact.trajectory:
            recorded += self.trajectory_to_examples(
                impact.trajectory,
                baseline_score=impact.baseline_trajectory.final_score if impact.baseline_trajectory else 0.5,
                injection_text=injection_text,
                context=f"Injection sim: delta={impact.quality_delta:.4f}",
            )
        return recorded
