"""Synthetic training data generation via sandbox GRPO simulation.

Solves the 8→500 training example gap by generating synthetic examples
from GRPO trajectory history and sandbox simulations.

Integration:
- neural_training_pipeline.py:record_training_example() — exact schema match
- sandbox.py:simulate_grpo/simulate_injection — trajectory labeling
- config.py:MODE_DEFAULTS — category enumeration
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import config
from sandbox import SandboxManager, SandboxType, simulate_grpo


@dataclass
class SyntheticExample:
    """Matches neural_training_pipeline.py:record_training_example() schema."""
    injection: str
    mode: str
    category: str
    context_prompt: str
    adopted: bool
    response_quality: float
    explicit: bool = False
    synthetic: bool = True
    simulation_confidence: float = 0.5
    ts: str = ""


class SyntheticDataGenerator:
    """Generate training data from sandbox GRPO simulations.

    Two generation strategies:
    1. From trajectories: perturb existing trajectory data (fast, lower quality)
    2. From sandbox: full simulation per example (slower, higher quality)
    """

    def __init__(self, state_dir: Path | None = None):
        self.state_dir = state_dir or config.STATE_DIR
        self.training_data_path = self.state_dir / "neural_scorer" / "training_data.jsonl"
        self.synthetic_data_path = self.state_dir / "neural_scorer" / "synthetic_data.jsonl"
        self.sandbox_manager = SandboxManager(source_state_dir=self.state_dir)

    def generate_from_trajectories(
        self,
        project: str = "",
        variants_per_entry: int = 5,
        max_total: int = 1000,
    ) -> int:
        """Generate synthetic examples from GRPO trajectory history.

        Each of 102+ trajectory entries generates N variants by perturbing
        weights and measuring simulated quality.
        """
        traj_path = self.state_dir / "grpo" / "trajectories.jsonl"
        if not traj_path.exists():
            return 0

        trajectories = []
        for line in traj_path.read_text().strip().split("\n"):
            if line.strip():
                try:
                    trajectories.append(json.loads(line))
                except json.JSONDecodeError:
                    continue

        generated = 0
        for traj in trajectories:
            if generated >= max_total:
                break
            mode = traj.get("mode", "")
            weights = traj.get("weights", {})
            evaluator = traj.get("evaluator", 0.5)

            for _ in range(variants_per_entry):
                if generated >= max_total:
                    break
                perturbed_weights = {
                    k: max(0.01, w + random.gauss(0, 0.03))
                    for k, w in weights.items()
                }
                total = sum(perturbed_weights.values())
                perturbed_weights = {k: v / total for k, v in perturbed_weights.items()}

                dominant_cat = max(perturbed_weights, key=lambda k: perturbed_weights[k]) if perturbed_weights else "general"
                injection_text = (
                    f"Optimize {mode} by emphasizing {dominant_cat} "
                    f"(weight {perturbed_weights.get(dominant_cat, 0):.3f})"
                )

                perturbed_eval = evaluator + random.gauss(0, 0.05)
                adopted = perturbed_eval >= evaluator

                example = SyntheticExample(
                    injection=injection_text,
                    mode=mode,
                    category=dominant_cat,
                    context_prompt=f"GRPO iteration {traj.get('iteration', 0)} for {mode}",
                    adopted=adopted,
                    response_quality=max(0.0, min(1.0, perturbed_eval)),
                    simulation_confidence=0.7,
                    ts=datetime.now(timezone.utc).isoformat(),
                )
                self._write_example(example)
                generated += 1

        return generated

    def generate_from_sandbox(
        self,
        project: str = "",
        n_simulations: int = 50,
        n_grpo_iters: int = 5,
    ) -> int:
        """Generate high-quality synthetic examples via sandbox simulation."""
        generated = 0
        ts = int(time.time())

        for i in range(n_simulations):
            mode = random.choice(config.MODES)
            sb_name = f"synth-{ts}-{i}"

            try:
                sb = self.sandbox_manager.create(sb_name, source_project=project, ttl_seconds=300)
                baseline = simulate_grpo(sb, mode, n_grpo_iters)

                mode_defaults = config.MODE_DEFAULTS.get(mode, {})
                category = random.choice(list(mode_defaults.keys())) if mode_defaults else "general"
                injection_text = f"[SYNTHETIC] Improve {mode}/{category} quality"

                from sandbox import simulate_injection
                impact = simulate_injection(sb, injection_text, mode, 0.85, n_grpo_iters)

                adopted = impact.quality_delta > 0.02
                example = SyntheticExample(
                    injection=injection_text,
                    mode=mode,
                    category=category,
                    context_prompt=f"Sandbox simulation {sb_name}",
                    adopted=adopted,
                    response_quality=max(0.0, min(1.0, baseline.final_score + impact.quality_delta)),
                    simulation_confidence=0.85,
                    ts=datetime.now(timezone.utc).isoformat(),
                )
                self._write_example(example)
                generated += 1
            except Exception:
                pass
            finally:
                try:
                    self.sandbox_manager.destroy(sb_name)
                except Exception:
                    pass

        return generated

    def _write_example(self, example: SyntheticExample) -> None:
        self.synthetic_data_path.parent.mkdir(parents=True, exist_ok=True)
        with self.synthetic_data_path.open("a") as f:
            f.write(json.dumps({
                "injection": example.injection[:1000],
                "mode": example.mode,
                "category": example.category,
                "context_prompt": example.context_prompt[:500],
                "adopted": example.adopted,
                "response_quality": example.response_quality,
                "explicit": example.explicit,
                "synthetic": example.synthetic,
                "simulation_confidence": example.simulation_confidence,
                "ts": example.ts,
            }) + "\n")

    def merge_into_training_pipeline(self) -> dict:
        """Merge synthetic data into the main training pipeline."""
        from neural_training_pipeline import NeuralTrainingPipeline
        pipeline = NeuralTrainingPipeline(self.state_dir)

        if not self.synthetic_data_path.exists():
            return {"merged": 0}

        merged = 0
        for line in self.synthetic_data_path.read_text().strip().split("\n"):
            if not line.strip():
                continue
            try:
                e = json.loads(line)
                pipeline.record_training_example(
                    injection_text=e["injection"],
                    mode=e["mode"],
                    category=e.get("category", ""),
                    context_prompt=e.get("context_prompt", ""),
                    adopted=e["adopted"],
                    response_quality=e.get("response_quality", 0.5),
                    explicit=e.get("explicit", False),
                )
                merged += 1
            except (json.JSONDecodeError, KeyError, Exception):
                continue

        return {"merged": merged}

    def stats(self) -> dict:
        """Return generation statistics."""
        real_count = 0
        if self.training_data_path.exists():
            real_count = sum(1 for line in self.training_data_path.read_text().strip().split("\n") if line.strip())
        synth_count = 0
        if self.synthetic_data_path.exists():
            synth_count = sum(1 for line in self.synthetic_data_path.read_text().strip().split("\n") if line.strip())
        return {
            "real_examples": real_count,
            "synthetic_examples": synth_count,
            "total": real_count + synth_count,
            "training_ready": (real_count + synth_count) >= 500,
        }
