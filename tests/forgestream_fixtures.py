"""ForgeStream test fixture generator.

Produces realistic ForgeStream events and meeting sequences
for integration testing without requiring a live ForgeStream bridge.
"""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4


class ForgeStreamFixtures:
    """Generate realistic ForgeStream events for testing."""

    SAMPLE_CLAIMS = [
        "The authentication module uses JWT tokens with RS256",
        "Database queries are not indexed on the user_id column",
        "We deploy using GitHub Actions with manual approval gates",
        "The API rate limiter handles burst traffic correctly",
        "Error handling in the payment flow is missing retry logic",
    ]

    SAMPLE_SEEDS = [
        "Consider caching the frequently accessed user profiles",
        "Explore event sourcing for the audit trail",
        "Investigate WebSocket for real-time dashboard updates",
    ]

    SAMPLE_CONTRADICTIONS = [
        "Ryan said the DB has indexes but schema.sql shows none",
        "Claim: API handles 10k RPS — load test shows 2k max",
    ]

    def generate_meeting_sequence(
        self, n_meetings: int = 10, trajectory: str = "rising"
    ) -> list[dict]:
        """Generate a sequence of meeting results with realistic e_meso trajectory."""
        meetings = []
        base_time = datetime.now(timezone.utc) - timedelta(days=n_meetings)

        for i in range(n_meetings):
            if trajectory == "rising":
                e_meso = 0.4 + 0.04 * i + random.uniform(-0.05, 0.05)
            elif trajectory == "falling":
                e_meso = 0.8 - 0.03 * i + random.uniform(-0.05, 0.05)
            elif trajectory == "stalling":
                e_meso = 0.6 + random.uniform(-0.02, 0.02)
            else:
                e_meso = random.uniform(0.3, 0.9)

            e_meso = max(0.0, min(1.0, e_meso))
            ts = (base_time + timedelta(days=i)).isoformat()

            meetings.append({
                "meeting_name": f"standup-{i+1}",
                "e_meso": round(e_meso, 4),
                "meeting_count": i + 1,
                "weights": {
                    "evaluator_sigma": 0.2,
                    "rapport_target_bias": 0.2,
                    "config_sensitivity": 0.2,
                    "prompt_exploration": 0.2,
                    "meeting_count_trust": 0.2,
                },
                "rapport_weights": {
                    "attentiveness": round(0.6 + random.uniform(-0.1, 0.1), 3),
                    "positivity": round(0.7 + random.uniform(-0.1, 0.1), 3),
                    "coordination": round(0.5 + random.uniform(-0.1, 0.1), 3),
                    "symmetry": round(0.55 + random.uniform(-0.1, 0.1), 3),
                },
                "claim_count": random.randint(2, 8),
                "consensus_claim_count": random.randint(1, 4),
                "bottleneck_count": random.randint(0, 2),
                "timestamp": ts,
            })

        return meetings

    def generate_event_stream(self, n_events: int = 50) -> list[dict]:
        """Generate ECEF events across types with cross-references."""
        events = []
        base_time = datetime.now(timezone.utc) - timedelta(hours=2)

        event_types = ["claim", "contradiction", "seed", "rapport_score",
                       "verified_finding", "requirement"]
        type_weights = [0.4, 0.1, 0.15, 0.15, 0.1, 0.1]

        for i in range(n_events):
            fs_type = random.choices(event_types, weights=type_weights, k=1)[0]
            ts = (base_time + timedelta(minutes=i * 2)).isoformat()
            event_id = str(uuid4())

            payload = {"forgestream_type": fs_type}

            if fs_type == "claim":
                payload["text"] = random.choice(self.SAMPLE_CLAIMS)
                payload["confidence"] = round(random.uniform(0.6, 0.95), 2)
                payload["speaker_id"] = f"speaker-{random.randint(1, 4)}"
            elif fs_type == "contradiction":
                payload["description"] = random.choice(self.SAMPLE_CONTRADICTIONS)
                payload["confidence"] = round(random.uniform(0.7, 0.9), 2)
            elif fs_type == "seed":
                payload["description"] = random.choice(self.SAMPLE_SEEDS)
            elif fs_type == "rapport_score":
                payload["attentiveness"] = round(random.uniform(0.4, 0.9), 3)
                payload["positivity"] = round(random.uniform(0.5, 0.95), 3)
                payload["coordination"] = round(random.uniform(0.3, 0.8), 3)
                payload["symmetry"] = round(random.uniform(0.4, 0.85), 3)
                payload["meeting_name"] = "standup-live"
            elif fs_type == "verified_finding":
                payload["description"] = "Confirmed: DB indexes exist on user_id"
                payload["confidence"] = round(random.uniform(0.8, 0.95), 2)
                payload["sources"] = ["schema.sql", "migration_003.sql"]
            elif fs_type == "requirement":
                payload["description"] = "Must support OAuth2 PKCE flow"
                payload["priority"] = random.choice(["high", "medium", "low"])

            events.append({
                "event_id": event_id,
                "event_type": f"forgestream_{fs_type}",
                "session_id": "test-session-001",
                "timestamp": ts,
                "payload": payload,
                "event_batch_id": f"batch-{i // 10}",
            })

        return events

    def seed_state_dir(self, state_dir: Path, n_meetings: int = 10) -> None:
        """Write fixtures to state directory for integration testing."""
        state_dir.mkdir(parents=True, exist_ok=True)

        meetings = self.generate_meeting_sequence(n_meetings, trajectory="rising")
        meetings_path = state_dir / "forgestream_meetings.jsonl"
        with meetings_path.open("w") as f:
            for m in meetings:
                f.write(json.dumps(m) + "\n")

        events = self.generate_event_stream(n_events=30)
        events_path = state_dir / "event_log.jsonl"
        with events_path.open("a") as f:
            for e in events:
                f.write(json.dumps(e) + "\n")
