"""Adaptive Mode Evolution -- LinUCB bandits + prompt evolution for mode optimization.

- ModeConsultationBandit: LinUCB contextual bandit deciding whether to consult each mode
- ModeHealthReport: Per-mode adoption statistics per 100 GRPO iterations
- Prompt evolution protocol: REDESIGN / AMPLIFY / MAINTAIN
- Cross-project pattern transfer

Section 6 of SPEC_SENTINEL_V3_ARCHITECTURE.md
"""

from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Optional
from uuid import uuid4

from pydantic import BaseModel, Field

import config

logger = logging.getLogger("sentinel.mode_evolution")


# --- LinUCB Mode Consultation Bandit ---

class ModeConsultationBandit:
    """LinUCB contextual bandit deciding whether to consult each mode.

    One bandit per mode. Context: 8-dim query feature vector.
    Actions: {consult, skip}. Reward: +1 adopted, 0 no output, -0.5 dismissed.

    ACQO curriculum: first 50 events -> always consult all modes.
    """

    def __init__(self, modes: Optional[list[str]] = None,
                 feature_dim: int = 8, lambda_reg: float = 1.0):
        self._feature_dim = feature_dim
        self._lambda_reg = lambda_reg
        self._modes = modes or config.ALL_MODES
        self.event_count: int = 0

        # Per-mode LinUCB: A (d×d identity), b (d-dim zero)
        self.bandits: dict[str, dict] = {}
        for mode in self._modes:
            self.bandits[mode] = {
                "A": [[lambda_reg if i == j else 0.0 for j in range(feature_dim)]
                      for i in range(feature_dim)],
                "b": [0.0] * feature_dim,
            }

    def should_consult(self, mode: str, features: list[float]) -> bool:
        """Returns True if mode should be consulted for this event."""
        if self.event_count < 50:
            return True  # ACQO exploration

        bandit = self.bandits.get(mode)
        if not bandit:
            return True

        try:
            A_mat = bandit["A"]
            b_vec = bandit["b"]
            # Diagonal approximation for A^{-1}
            theta = [b_vec[i] / max(A_mat[i][i], 1e-10) for i in range(self._feature_dim)]
            predicted = sum(t * f for t, f in zip(theta, features))
            exploration = sum(f * f / max(A_mat[i][i], 1e-10)
                             for i, f in enumerate(features))
            ucb = predicted + 1.414 * math.sqrt(max(0, exploration))
            return ucb > -0.1  # Skip only if strongly negative
        except Exception:
            return True

    def update(self, mode: str, features: list[float], reward: float) -> None:
        """Update ridge regression model: A += x*x^T, b += reward*x."""
        self.event_count += 1
        bandit = self.bandits.get(mode)
        if not bandit:
            return

        A_mat = bandit["A"]
        b_vec = bandit["b"]
        for i in range(self._feature_dim):
            b_vec[i] += reward * features[i]
            for j in range(self._feature_dim):
                A_mat[i][j] += features[i] * features[j]

    def build_features(
        self,
        event_type: str,
        thinking_block_length: int = 0,
        correction_count: int = 0,
        time_in_session_minutes: float = 0.0,
        mode_queue_depth: int = 0,
    ) -> list[float]:
        """Build the 8-dim feature vector for LinUCB."""
        # One-hot for event type (4 dims)
        event_onehot = [0.0, 0.0, 0.0, 0.0]
        event_map = {"user_prompt": 0, "pre_tool": 1, "post_tool": 2, "stop": 3}
        idx = event_map.get(event_type, 0)
        event_onehot[idx] = 1.0

        return [
            *event_onehot,
            min(1.0, thinking_block_length / 10_000),
            min(1.0, correction_count / 5),
            min(1.0, time_in_session_minutes / 60),
            min(1.0, mode_queue_depth / getattr(config, "BACKPRESSURE_THRESHOLD", 2000)),
        ]

    def save(self, path: Path) -> None:
        """Persist bandit state."""
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "event_count": self.event_count,
            "bandits": {
                mode: {"A": b["A"], "b": b["b"]}
                for mode, b in self.bandits.items()
            },
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.rename(path)

    def load(self, path: Path) -> None:
        """Load persisted bandit state."""
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text())
            self.event_count = data.get("event_count", 0)
            for mode, bd in data.get("bandits", {}).items():
                if mode in self.bandits:
                    self.bandits[mode]["A"] = bd["A"]
                    self.bandits[mode]["b"] = bd["b"]
        except (json.JSONDecodeError, KeyError):
            logger.debug("Failed to load bandit state from %s", path)


# --- Mode Health Report ---

class ModeHealthReport(BaseModel):
    """Generated every 100 GRPO iterations per mode."""
    mode: str = ""
    iteration_range: tuple[int, int] = (0, 0)
    adoption_rate: float = 0.0
    total_injections: int = 0
    strongest_categories: list[str] = Field(default_factory=list)
    weakest_categories: list[str] = Field(default_factory=list)
    meta_learner_consult_rate: float = 0.0
    example_adopted: list[str] = Field(default_factory=list)
    example_dismissed: list[str] = Field(default_factory=list)


class PromptEvolutionAction(str, Enum):
    REDESIGN = "redesign"
    AMPLIFY = "amplify"
    MAINTAIN = "maintain"


def compute_evolution_action(report: ModeHealthReport) -> PromptEvolutionAction:
    if report.adoption_rate < 0.15:
        return PromptEvolutionAction.REDESIGN
    elif report.adoption_rate > 0.40:
        return PromptEvolutionAction.AMPLIFY
    return PromptEvolutionAction.MAINTAIN


def generate_evolution_prompt(
    report: ModeHealthReport,
    action: PromptEvolutionAction,
) -> Optional[str]:
    """Generate a system message for the mode terminal to adjust its behavior."""
    if action == PromptEvolutionAction.MAINTAIN:
        return None

    if action == PromptEvolutionAction.REDESIGN:
        weakest = ", ".join(report.weakest_categories[:3]) or "unknown"
        examples = "; ".join(report.example_dismissed[:2]) or "none"
        return (
            f"[MODE EVOLUTION] Your adoption rate is {report.adoption_rate:.0%} "
            f"(iterations {report.iteration_range[0]}-{report.iteration_range[1]}). "
            f"Weakest categories: {weakest}. "
            f"Example dismissed: {examples}. "
            f"REDESIGN: Focus analysis on your strongest categories and "
            f"reduce effort on areas users consistently dismiss."
        )

    if action == PromptEvolutionAction.AMPLIFY:
        strongest = ", ".join(report.strongest_categories[:3]) or "unknown"
        examples = "; ".join(report.example_adopted[:2]) or "none"
        return (
            f"[MODE EVOLUTION] Your adoption rate is {report.adoption_rate:.0%} "
            f"(iterations {report.iteration_range[0]}-{report.iteration_range[1]}). "
            f"Users consistently adopt findings about: {strongest}. "
            f"Example adopted: {examples}. "
            f"AMPLIFY: Increase focus on these areas."
        )

    return None


# --- Cross-Project Pattern Transfer ---

def transfer_top_findings(
    source_findings: list[dict],
    k: int = 10,
    seed_q_value: float = 0.3,
) -> list[dict]:
    """Extract top-k adopted findings from source, prepare for target seeding.

    Seeded findings start with q_value=0.3 (exploration default).
    After 20 exposures in target: if adoption_rate < 10%, mark as non_transferable.
    """
    # Sort by Q-value (proxy for adoption success in source)
    sorted_findings = sorted(source_findings, key=lambda f: f.get("q_value", 0), reverse=True)

    transferred = []
    for finding in sorted_findings[:k]:
        if finding.get("q_value", 0) < 0.6:
            continue  # Only transfer high-value findings

        transferred.append({
            **finding,
            "id": str(uuid4()),  # New ID for target project
            "q_value": seed_q_value,
            "access_count": 0,
            "transfer_source": finding.get("id", ""),
            "transfer_exposures": 0,
            "non_transferable": False,
        })

    return transferred
