"""CEGL (Convergence-Evaluator-Gradient-Learning) unified cycle.

Orchestrates all four pillars of the self-improving loop:
  C: Convergence prediction via sandbox
  E: Evaluator training data generation
  G: Batch gradient estimation (100x effective batch size)
  L: Order 3 hyperparameter optimization (only on stall)

Trigger conditions:
  - Every 10 GRPO iterations (scheduled)
  - Convergence stall detected
  - 50+ new real training examples
  - Manual invocation

Resource budget: ~60s total, pure Python (no API calls).

Integration:
  - Triggered from daemon.py GRPO cycle or sleep_cycle.py consolidation
  - Logs to cegl_cycles.jsonl for observability
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from enum import Enum

import config

logger = logging.getLogger("sentinel")


class CEGLPillar(str, Enum):
    CONVERGENCE = "convergence"
    EVALUATOR = "evaluator"
    GRADIENT = "gradient"
    LEARNING = "learning"


@dataclass
class CEGLCycleResult:
    pillars_executed: list[str]
    total_duration_ms: float
    convergence_prediction: dict | None = None
    evaluator_examples_generated: int = 0
    gradient_best_sigma: float = 0.0
    learning_best_config: dict | None = None
    trigger: str = ""


class CEGLCycle:
    """Unified CEGL execution controller."""

    def __init__(self, project: str):
        self.project = project
        self.log_path = config.STATE_DIR / "cegl_cycles.jsonl"

    def should_run(self, grpo_iteration: int, last_cycle_iteration: int) -> bool:
        """Check if CEGL cycle should run this iteration."""
        if grpo_iteration - last_cycle_iteration >= 10:
            return True
        try:
            from convergence_predictor import predict_convergence
            for mode in config.MODES[:2]:
                pred = predict_convergence(self.project, mode, n_ahead=5)
                if pred.stall_detected:
                    return True
        except Exception:
            pass
        return False

    def run(self, trigger: str = "scheduled") -> CEGLCycleResult:
        """Execute one full CEGL cycle."""
        start = time.monotonic()
        result = CEGLCycleResult(pillars_executed=[], trigger=trigger, total_duration_ms=0)

        # C: Convergence prediction
        try:
            from convergence_predictor import predict_convergence
            pred = predict_convergence(self.project, "arch_sentinel", n_ahead=10)
            result.convergence_prediction = {
                "mode": pred.mode,
                "current_gap": pred.current_gap,
                "predicted_gap": pred.predicted_gap_n,
                "velocity": pred.convergence_velocity,
                "stall": pred.stall_detected,
                "recommendation": pred.recommendation,
            }
            result.pillars_executed.append("convergence")
        except Exception as e:
            logger.warning("CEGL Convergence pillar failed: %s", e)

        # E: Evaluator training data generation
        try:
            from synthetic_data_generator import SyntheticDataGenerator
            gen = SyntheticDataGenerator()
            count = gen.generate_from_trajectories(
                project=self.project, variants_per_entry=3, max_total=100,
            )
            result.evaluator_examples_generated = count
            result.pillars_executed.append("evaluator")
        except Exception as e:
            logger.warning("CEGL Evaluator pillar failed: %s", e)

        # G: Batch gradient estimation
        try:
            from batch_gradient_estimator import estimate_batch_gradient
            grad = estimate_batch_gradient(self.project, "arch_sentinel", n_perturbations=50)
            result.gradient_best_sigma = grad.best_sigma
            result.pillars_executed.append("gradient")
        except Exception as e:
            logger.warning("CEGL Gradient pillar failed: %s", e)

        # L: Hyperparameter optimization (only if stall detected)
        if result.convergence_prediction and result.convergence_prediction.get("stall"):
            try:
                from hyper_optimizer import search_hyperparameters
                hyper = search_hyperparameters(self.project, n_sim_iters=10)
                result.learning_best_config = {
                    "blend_ratio": hyper.best_config.blend_ratio,
                    "weight_floor": hyper.best_config.weight_floor,
                    "velocity": hyper.best_velocity,
                    "diagnosis": hyper.stall_diagnosis,
                }
                result.pillars_executed.append("learning")
            except Exception as e:
                logger.warning("CEGL Learning pillar failed: %s", e)

        result.total_duration_ms = (time.monotonic() - start) * 1000
        self._log_cycle(result)
        return result

    def _log_cycle(self, result: CEGLCycleResult) -> None:
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "trigger": result.trigger,
            "pillars": result.pillars_executed,
            "duration_ms": round(result.total_duration_ms, 1),
            "evaluator_examples": result.evaluator_examples_generated,
            "gradient_sigma": result.gradient_best_sigma,
            "stall_diagnosis": (result.learning_best_config or {}).get("diagnosis", ""),
        }
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception:
            pass
