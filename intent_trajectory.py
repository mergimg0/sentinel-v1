"""Intent Trajectory — cross-session user behavior model.

SOS framing: Intent drift is an observable on the SOS orbit. The scope_ratio
(actual_files / expected_files) measures how far the realized trajectory
deviates from the stated intent. Systematic under-estimation (scope_ratio > 1.5)
indicates the evaluator E is not capturing task complexity — the orbit converges
but to a basin whose ceiling M_B is set by incomplete intent modeling.
Cross-session trajectory analysis reveals whether the user-system pair is
converging to well-calibrated intent (scope_ratio → 1.0) or drifting.

Tracks delta between stated intent (first prompt) and actual execution (files/tools).
Trajectory across sessions reveals systematic under/over-estimation patterns.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from state import StateManager

_STOPWORDS = {"the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
              "have", "has", "had", "do", "does", "did", "will", "would", "could",
              "should", "may", "might", "must", "shall", "can", "to", "of", "in",
              "for", "on", "with", "at", "by", "from", "it", "this", "that", "and",
              "or", "but", "not", "no", "if", "then", "so", "i", "me", "my", "we"}

_SCOPE_KEYWORDS = {
    "fix": 3, "bug": 3, "typo": 1, "rename": 2,
    "implement": 6, "add": 5, "create": 5, "build": 7,
    "refactor": 8, "split": 6, "extract": 5, "move": 4,
    "update": 4, "change": 3, "modify": 3, "edit": 2,
    "delete": 2, "remove": 2, "clean": 4,
    "test": 3, "review": 5, "audit": 6,
}


def _estimate_scope(prompt: str) -> int:
    """Estimate expected file count from prompt keywords."""
    words = set(prompt.lower().split()) - _STOPWORDS
    scores = [v for k, v in _SCOPE_KEYWORDS.items() if k in words]
    return max(scores) if scores else 4


class IntentTrajectory:
    """Track intent-execution gap across sessions."""

    def __init__(self, state: StateManager):
        self.state = state
        self._path = state.state_dir / "intent_trajectory.jsonl"

    def record_session_delta(self, session_id: str, context: dict) -> dict:
        """Compute and record intent-execution delta for a completed session."""
        files_touched = context.get("files_touched", [])
        recent_prompts = context.get("recent_prompts", [])
        turn_count = context.get("turn_count", 0)

        if turn_count < 3 or not recent_prompts:
            return {}

        first_prompt = recent_prompts[0].get("summary", "")
        expected = _estimate_scope(first_prompt)
        actual = len(set(files_touched))
        scope_ratio = actual / max(expected, 1)

        delta = {
            "session_id": session_id,
            "ts": datetime.now(timezone.utc).isoformat(),
            "first_prompt": first_prompt[:200],
            "turn_count": turn_count,
            "files_actual": actual,
            "files_expected": expected,
            "scope_ratio": round(scope_ratio, 3),
            "signal": (
                "scope_explosion" if scope_ratio > 2.0 else
                "scope_creep" if scope_ratio > 1.5 else
                "well_calibrated" if 0.7 <= scope_ratio <= 1.3 else
                "scope_under" if scope_ratio < 0.5 else
                "normal"
            ),
        }

        with self._path.open("a") as f:
            f.write(json.dumps(delta) + "\n")
        return delta

    def get_trajectory(self, n: int = 10) -> list[dict]:
        if not self._path.exists():
            return []
        entries = []
        for line in self._path.read_text().strip().split("\n"):
            if line.strip():
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return entries[-n:]

    def compute_drift(self) -> dict:
        trajectory = self.get_trajectory(10)
        if len(trajectory) < 3:
            return {"drift": "insufficient_data", "sessions": len(trajectory)}

        ratios = [t["scope_ratio"] for t in trajectory]
        mean_ratio = sum(ratios) / len(ratios)
        trend = ratios[-1] - ratios[0]
        explosions = sum(1 for t in trajectory if t["signal"] == "scope_explosion")

        return {
            "drift": (
                "systematic_underestimation" if mean_ratio > 1.5 else
                "systematic_overestimation" if mean_ratio < 0.6 else
                "well_calibrated"
            ),
            "mean_scope_ratio": round(mean_ratio, 3),
            "trend": round(trend, 3),
            "explosion_rate": explosions / len(trajectory),
            "sessions_analyzed": len(trajectory),
        }
