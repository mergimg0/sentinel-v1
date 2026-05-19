"""Neural ↔ Heuristic graduated cutover manager.

Three-phase transition: Shadow → AB Test → Primary.
Persists state to neural_scorer/cutover_state.json.

Integration: called from grpo.py:SentinelGRPO._evaluate() at line 237-249.
The existing code checks neural_scorer first — this adds phase-gated logic.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import config


class CutoverPhase(str, Enum):
    SHADOW = "shadow"       # Phase 1: Neural scores computed but not used
    AB_TEST = "ab_test"     # Phase 2: 50% neural, 50% heuristic
    PRIMARY = "primary"     # Phase 3: Neural primary, heuristic fallback


@dataclass
class CutoverState:
    phase: CutoverPhase = CutoverPhase.SHADOW
    shadow_concordance: float = 0.0
    shadow_iterations: int = 0
    ab_test_neural_wins: int = 0
    ab_test_heuristic_wins: int = 0
    ab_test_iterations: int = 0
    model_version: str = ""

    SHADOW_MIN_ITERS: int = 50
    SHADOW_MIN_CONCORDANCE: float = 0.7
    AB_TEST_MIN_ITERS: int = 100
    AB_TEST_MIN_WIN_RATE: float = 0.55

    def should_advance(self) -> bool:
        if self.phase == CutoverPhase.SHADOW:
            return (
                self.shadow_iterations >= self.SHADOW_MIN_ITERS
                and self.shadow_concordance >= self.SHADOW_MIN_CONCORDANCE
            )
        if self.phase == CutoverPhase.AB_TEST:
            total = self.ab_test_neural_wins + self.ab_test_heuristic_wins
            if total < self.AB_TEST_MIN_ITERS:
                return False
            win_rate = self.ab_test_neural_wins / max(total, 1)
            return win_rate >= self.AB_TEST_MIN_WIN_RATE
        return False

    def use_neural_this_iteration(self) -> bool:
        """Whether to use neural scoring for this GRPO iteration."""
        if self.phase == CutoverPhase.SHADOW:
            return False
        if self.phase == CutoverPhase.AB_TEST:
            return random.random() < 0.5
        return True


class NeuralCutoverManager:
    """Manages graduated neural↔heuristic transition.

    SOS framing: Replacing heuristic E with neural E changes the
    convergence limit L but preserves the convergence guarantee
    (Theorem 2.5) if the new E is monotone. Shadow concordance
    measures monotonicity agreement (70% threshold).
    """

    def __init__(self, state_dir: Path | None = None):
        self.state_dir = (state_dir or config.STATE_DIR) / "neural_scorer"
        self.state_path = self.state_dir / "cutover_state.json"
        self.state = self._load()

    def _load(self) -> CutoverState:
        if self.state_path.exists():
            try:
                d = json.loads(self.state_path.read_text())
                return CutoverState(
                    phase=CutoverPhase(d.get("phase", "shadow")),
                    shadow_concordance=d.get("shadow_concordance", 0.0),
                    shadow_iterations=d.get("shadow_iterations", 0),
                    ab_test_neural_wins=d.get("ab_test_neural_wins", 0),
                    ab_test_heuristic_wins=d.get("ab_test_heuristic_wins", 0),
                    ab_test_iterations=d.get("ab_test_iterations", 0),
                    model_version=d.get("model_version", ""),
                )
            except (json.JSONDecodeError, ValueError):
                pass
        return CutoverState()

    def _save(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps({
            "phase": self.state.phase.value,
            "shadow_concordance": self.state.shadow_concordance,
            "shadow_iterations": self.state.shadow_iterations,
            "ab_test_neural_wins": self.state.ab_test_neural_wins,
            "ab_test_heuristic_wins": self.state.ab_test_heuristic_wins,
            "ab_test_iterations": self.state.ab_test_iterations,
            "model_version": self.state.model_version,
        }, indent=2))

    def record_shadow_comparison(self, neural_score: float, heuristic_score: float) -> None:
        """Record a shadow comparison (Phase 1). EMA of concordance."""
        self.state.shadow_iterations += 1
        concordant = abs(neural_score - heuristic_score) < 0.15
        alpha = 0.05
        self.state.shadow_concordance = (
            (1 - alpha) * self.state.shadow_concordance + alpha * (1.0 if concordant else 0.0)
        )
        if self.state.should_advance():
            self.state.phase = CutoverPhase.AB_TEST
        self._save()

    def record_ab_result(self, neural_quality: float, heuristic_quality: float) -> None:
        """Record A/B test result (Phase 2)."""
        self.state.ab_test_iterations += 1
        if neural_quality > heuristic_quality:
            self.state.ab_test_neural_wins += 1
        else:
            self.state.ab_test_heuristic_wins += 1
        if self.state.should_advance():
            self.state.phase = CutoverPhase.PRIMARY
        self._save()

    def on_model_retrained(self, version: str) -> None:
        """Reset to Shadow when model is retrained. Prevents stale model in production."""
        self.state.phase = CutoverPhase.SHADOW
        self.state.shadow_iterations = 0
        self.state.shadow_concordance = 0.0
        self.state.model_version = version
        self._save()

    def get_status(self) -> dict:
        """Return current cutover status for observability."""
        total_ab = self.state.ab_test_neural_wins + self.state.ab_test_heuristic_wins
        return {
            "phase": self.state.phase.value,
            "shadow_concordance": round(self.state.shadow_concordance, 4),
            "shadow_iterations": self.state.shadow_iterations,
            "ab_test_win_rate": round(self.state.ab_test_neural_wins / max(total_ab, 1), 4),
            "ab_test_iterations": total_ab,
            "model_version": self.state.model_version,
        }
