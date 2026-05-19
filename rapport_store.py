"""Longitudinal rapport tracking across meetings (Novelty 5).

AGGREGATE ONLY per OT E3: no per-pair tracking until ForgeStream
diarizer fix provides real speaker_id. Tracks overall rapport scores
(attentiveness, positivity, coordination, symmetry) and computes trends.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import config
from injection_helpers import append_capped
from models import Insight

logger = logging.getLogger("sentinel")

_RAPPORT_DIMENSIONS = ("attentiveness", "positivity", "coordination", "symmetry")


class RapportStore:
    """Longitudinal rapport tracking across meetings (aggregate only)."""

    def __init__(self, state_dir: Path):
        self.state_dir = state_dir
        self.store_path = state_dir / "rapport_history.jsonl"

    def record_rapport(
        self, meeting_name: str, rapport_data: dict, timestamp: str
    ) -> None:
        """Record rapport scores from a meeting."""
        entry = {
            "meeting_name": meeting_name,
            "timestamp": timestamp or datetime.now(timezone.utc).isoformat(),
        }
        for dim in _RAPPORT_DIMENSIONS:
            val = rapport_data.get(dim)
            if val is not None:
                entry[dim] = round(float(val), 4)

        append_capped(self.store_path, json.dumps(entry), max_entries=200)

    def get_trend(self, n_meetings: int = 10) -> dict:
        """Compute rapport trend over last N meetings.

        Returns aggregate trends only (OT E3: no per-pair).
        """
        entries = self._read_entries()
        recent = entries[-n_meetings:]

        if len(recent) < 2:
            return {
                "overall_trend": 0.0,
                "n_meetings": len(recent),
                "dimension_trends": {},
                "alerts": [],
            }

        dimension_trends: dict[str, dict] = {}
        for dim in _RAPPORT_DIMENSIONS:
            values: list[float] = [
                float(e[dim]) for e in recent
                if e.get(dim) is not None
            ]
            if len(values) >= 2:
                slope = (values[-1] - values[0]) / max(len(values) - 1, 1)
                current = values[-1]
                mean = sum(values) / len(values)
                dimension_trends[dim] = {
                    "slope": round(slope, 4),
                    "current": round(current, 4),
                    "mean": round(mean, 4),
                    "improving": slope > 0.01,
                    "n_points": len(values),
                }

        # Overall trend: average of dimension slopes
        slopes = [dt["slope"] for dt in dimension_trends.values()]
        overall = sum(slopes) / len(slopes) if slopes else 0.0

        # Generate alerts
        alerts = []
        for dim, dt in dimension_trends.items():
            if dt["slope"] < -config.RAPPORT_ALERT_DECLINE_THRESHOLD and dt["n_points"] >= config.RAPPORT_ALERT_MIN_MEETINGS:
                alerts.append(
                    f"{dim} declined {abs(dt['slope']):.0%} per meeting "
                    f"over last {dt['n_points']} meetings"
                )

        # Seasonal pattern (day-of-week averages)
        seasonal = self._compute_seasonal(recent)

        return {
            "overall_trend": round(overall, 4),
            "n_meetings": len(recent),
            "dimension_trends": dimension_trends,
            "seasonal_pattern": seasonal,
            "alerts": alerts,
        }

    def generate_coaching_injection(self) -> Insight | None:
        """Generate coaching injection when rapport trends warrant it.

        Triggers (Novelty 7G coaching heuristics):
        - Any dimension declining > threshold over 3+ meetings
        - Overall rapport below session baseline for 3+ meetings
        """
        trend = self.get_trend(n_meetings=10)

        if not trend["alerts"]:
            return None

        parts = ["[SENTINEL:COACH] Rapport health alert:\n"]
        for alert in trend["alerts"][:3]:
            parts.append(f"- {alert}")

        # Novelty 7G: Apply coaching heuristics based on trend data
        suggestions = self._apply_coaching_rules(trend)
        if suggestions:
            parts.append("\nSuggested actions:")
            for s in suggestions[:3]:
                parts.append(f"- {s}")

        return Insight(
            insight_id="rapport-coaching-auto",
            mode="coach",
            injectable_text="\n".join(parts),
            confidence=0.7,
            status="pending",
        )

    @staticmethod
    def _apply_coaching_rules(trend: dict) -> list[str]:
        """Novelty 7G: coaching heuristics based on rapport trends."""
        suggestions = []
        dt = trend.get("dimension_trends", {})
        seasonal = trend.get("seasonal_pattern", {})

        # Rule 1: Overall decline
        if trend.get("overall_trend", 0) < -0.05 and trend.get("n_meetings", 0) >= 3:
            suggestions.append(
                "Overall rapport declining — open meetings with personal check-in, "
                "acknowledge contributions explicitly."
            )

        # Rule 2: Specific dimension drops
        for dim, info in dt.items():
            if info.get("slope", 0) < -0.08 and info.get("n_points", 0) >= 3:
                suggestions.append(
                    f"{dim.capitalize()} dropping ({info['slope']:.0%}/meeting) — "
                    f"focus on improving {dim} in next session."
                )

        # Rule 3: Day-of-week effect
        if seasonal:
            best_day = max(seasonal, key=seasonal.get)
            worst_day = min(seasonal, key=seasonal.get)
            if seasonal[best_day] - seasonal[worst_day] > 0.1:
                suggestions.append(
                    f"{worst_day.capitalize()} meetings score lower than {best_day}. "
                    f"Consider rescheduling key discussions."
                )

        return suggestions

    def _read_entries(self) -> list[dict]:
        """Read rapport history entries."""
        if not self.store_path.exists():
            return []
        entries = []
        for line in self.store_path.read_text().splitlines():
            try:
                entries.append(json.loads(line))
            except (ValueError, json.JSONDecodeError):
                continue
        return entries

    def _compute_seasonal(self, entries: list[dict]) -> dict:
        """Compute day-of-week average rapport."""
        day_scores: dict[str, list[float]] = {}
        for e in entries:
            try:
                ts = datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00"))
                day_name = ts.strftime("%A").lower()
                values = [e.get(d, 0) for d in _RAPPORT_DIMENSIONS if e.get(d) is not None]
                if values:
                    day_scores.setdefault(day_name, []).append(sum(values) / len(values))
            except (ValueError, KeyError, TypeError):
                continue

        return {
            day: round(sum(scores) / len(scores), 4)
            for day, scores in day_scores.items()
            if scores
        }
