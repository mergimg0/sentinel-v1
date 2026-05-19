"""Meeting quality forecasting — predict E(π) for next meeting (Novelty 7C).

Simple regression over forgestream_meetings.jsonl to predict quality
from prep quality and trajectory.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger("sentinel")


class MeetingQualityForecaster:
    """Predict E(π) from prep quality and trajectory."""

    def __init__(self, state_dir: Path):
        self.meetings_path = state_dir / "forgestream_meetings.jsonl"

    def predict_next_e_meso(self) -> dict:
        """Linear regression over recent e_meso values + factors.

        Factors:
        - e_meso trajectory (slope of last 5 meetings)
        - claim_count trend (more claims = more engagement)
        - day-of-week effect (from historical data)
        """
        meetings = self._read_meetings()
        if len(meetings) < 3:
            return {
                "predicted_e_meso": 0.5,
                "confidence_interval": (0.3, 0.7),
                "factors": {},
                "n_meetings": len(meetings),
            }

        e_values = [m.get("e_meso", 0.5) for m in meetings[-10:]]
        claim_counts = [m.get("claim_count", 0) for m in meetings[-10:]]

        # Slope of e_meso trajectory
        n = len(e_values)
        slope = (e_values[-1] - e_values[0]) / max(n - 1, 1)

        # Mean and variance
        mean_e = sum(e_values) / n
        variance = sum((e - mean_e) ** 2 for e in e_values) / n
        std = variance ** 0.5

        # Claim trend factor
        mean_claims = sum(claim_counts) / max(len(claim_counts), 1)
        claim_factor = 0.0
        if len(claim_counts) >= 2:
            claim_slope = (claim_counts[-1] - claim_counts[0]) / max(len(claim_counts) - 1, 1)
            claim_factor = min(0.05, max(-0.05, claim_slope * 0.01))

        # Linear prediction: last value + slope + claim factor
        predicted = e_values[-1] + slope + claim_factor
        predicted = max(0.0, min(1.0, predicted))

        # Confidence interval: ±1.5 std
        ci_low = max(0.0, predicted - 1.5 * std)
        ci_high = min(1.0, predicted + 1.5 * std)

        # Day-of-week effect
        day_effect = self._compute_day_effect(meetings)

        return {
            "predicted_e_meso": round(predicted, 4),
            "confidence_interval": (round(ci_low, 4), round(ci_high, 4)),
            "factors": {
                "trajectory_slope": round(slope, 4),
                "claim_factor": round(claim_factor, 4),
                "mean_e": round(mean_e, 4),
                "std": round(std, 4),
                "day_effect": day_effect,
            },
            "n_meetings": n,
        }

    def _compute_day_effect(self, meetings: list[dict]) -> dict:
        """Day-of-week average e_meso."""
        from datetime import datetime
        day_values: dict[str, list[float]] = {}
        for m in meetings:
            try:
                ts = datetime.fromisoformat(m["timestamp"].replace("Z", "+00:00"))
                day = ts.strftime("%A").lower()
                day_values.setdefault(day, []).append(m.get("e_meso", 0.5))
            except (ValueError, KeyError, TypeError):
                continue
        return {
            day: round(sum(vals) / len(vals), 4)
            for day, vals in day_values.items()
            if vals
        }

    def _read_meetings(self) -> list[dict]:
        if not self.meetings_path.exists():
            return []
        meetings = []
        for line in self.meetings_path.read_text().splitlines():
            try:
                meetings.append(json.loads(line))
            except (ValueError, json.JSONDecodeError):
                continue
        return meetings
