"""Speaker accuracy and engagement model (Novelty 4 + 7D).

Tracks per-speaker claim accuracy over time (aggregate only per OT E3).
Builds longitudinal accuracy profiles from verification results.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from injection_helpers import append_capped

logger = logging.getLogger("sentinel")


class SpeakerAccuracyModel:
    """Track per-speaker claim accuracy over time."""

    def __init__(self, state_dir: Path):
        self.state_dir = state_dir
        self.model_path = state_dir / "speaker_accuracy.json"

    def record_verification(
        self, speaker_id: str, claim_verified: bool, confidence: float
    ) -> None:
        """Record a claim verification result for a speaker."""
        if not speaker_id:
            return

        profiles = self._load_profiles()
        profile = profiles.get(speaker_id, {
            "speaker_id": speaker_id,
            "total_claims": 0,
            "verified_count": 0,
            "accuracy_history": [],
        })

        profile["total_claims"] += 1
        if claim_verified:
            profile["verified_count"] += 1

        rate = profile["verified_count"] / max(1, profile["total_claims"])
        profile["accuracy_rate"] = round(rate, 4)

        # Rolling accuracy history (last 20 entries)
        profile["accuracy_history"].append(round(rate, 4))
        profile["accuracy_history"] = profile["accuracy_history"][-20:]

        profiles[speaker_id] = profile
        self._save_profiles(profiles)

    def get_speaker_profile(self, speaker_id: str) -> dict:
        """Return speaker accuracy profile."""
        profiles = self._load_profiles()
        return profiles.get(speaker_id, {
            "speaker_id": speaker_id,
            "total_claims": 0,
            "verified_count": 0,
            "accuracy_rate": 0.0,
            "accuracy_history": [],
        })

    def get_all_profiles(self) -> list[dict]:
        """Return all speaker profiles sorted by accuracy."""
        profiles = self._load_profiles()
        return sorted(
            profiles.values(),
            key=lambda p: p.get("accuracy_rate", 0),
            reverse=True,
        )

    def record_engagement(
        self, speaker_id: str, event_type: str, meeting_name: str
    ) -> None:
        """Record speaker engagement event (Novelty 7D).

        Tracks claim_rate, seed contribution per speaker (aggregate only).
        """
        if not speaker_id:
            return

        profiles = self._load_profiles()
        profile = profiles.get(speaker_id, {
            "speaker_id": speaker_id,
            "total_claims": 0,
            "verified_count": 0,
            "accuracy_history": [],
            "engagement": {},
        })

        engagement = profile.get("engagement", {})
        engagement[event_type] = engagement.get(event_type, 0) + 1
        engagement["total_events"] = engagement.get("total_events", 0) + 1
        profile["engagement"] = engagement

        profiles[speaker_id] = profile
        self._save_profiles(profiles)

    def get_engagement(self, speaker_id: str) -> dict:
        """Per-speaker engagement metrics (Novelty 7D, aggregate only)."""
        profile = self.get_speaker_profile(speaker_id)
        engagement = profile.get("engagement", {})
        total = engagement.get("total_events", 0)
        return {
            "speaker_id": speaker_id,
            "claim_rate": engagement.get("claim", 0) / max(1, total),
            "seed_contribution": engagement.get("seed", 0) / max(1, total),
            "total_events": total,
            "event_breakdown": {
                k: v for k, v in engagement.items() if k != "total_events"
            },
        }

    def _load_profiles(self) -> dict:
        if not self.model_path.exists():
            return {}
        try:
            return json.loads(self.model_path.read_text())
        except (ValueError, json.JSONDecodeError):
            return {}

    def _save_profiles(self, profiles: dict) -> None:
        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        self.model_path.write_text(json.dumps(profiles, indent=2))
