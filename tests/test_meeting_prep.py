"""Tests for meeting prep engine (Novelty 3) and rapport store (Novelty 5)."""

import json
import pytest
from datetime import datetime, timedelta, timezone

from meeting_prep import MeetingPrepEngine
from rapport_store import RapportStore
from models import Insight


class TestMeetingPrepEngine:
    @pytest.fixture
    def state_dir(self, tmp_path):
        d = tmp_path / "state"
        d.mkdir()
        (d / "modes" / "insight_miner").mkdir(parents=True)
        (d / "modes" / "orange_team").mkdir(parents=True)
        return d

    @pytest.fixture
    def engine(self, state_dir):
        return MeetingPrepEngine(state_dir)

    def _seed_claims(self, state_dir, n=5):
        events_file = state_dir / "modes" / "insight_miner" / "events.jsonl"
        now = datetime.now(timezone.utc)
        with events_file.open("w") as f:
            for i in range(n):
                event = {
                    "event_type": "forgestream_claim",
                    "timestamp": (now - timedelta(hours=i)).isoformat(),
                    "payload": {
                        "forgestream_type": "claim",
                        "text": f"The database module {i} needs optimization",
                        "confidence": 0.8,
                        "meeting_name": f"standup-{i}",
                    },
                }
                f.write(json.dumps(event) + "\n")

    def test_extract_unresolved_no_data(self, engine):
        result = engine.extract_unresolved_topics()
        assert result == []

    def test_extract_unresolved_with_claims(self, engine, state_dir):
        self._seed_claims(state_dir)
        result = engine.extract_unresolved_topics()
        assert len(result) > 0
        assert "text" in result[0]
        assert "age_hours" in result[0]

    def test_extract_unresolved_excludes_verified(self, state_dir):
        self._seed_claims(state_dir, n=3)
        # Add a verified finding that matches claim keywords
        ot_events = state_dir / "modes" / "orange_team" / "events.jsonl"
        with ot_events.open("w") as f:
            f.write(json.dumps({
                "event_type": "forgestream_verified",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "payload": {
                    "forgestream_type": "verified_finding",
                    "description": "The database module optimization is complete",
                },
            }) + "\n")
        engine = MeetingPrepEngine(state_dir)
        result = engine.extract_unresolved_topics()
        # Some claims should be filtered out due to keyword overlap
        assert len(result) < 3

    def test_predict_topics(self, engine, state_dir):
        self._seed_claims(state_dir)
        predictions = engine.predict_topics()
        # Should have at least unresolved topic predictions
        assert isinstance(predictions, list)

    def test_generate_prep_injection(self, engine, state_dir):
        self._seed_claims(state_dir)
        insight = engine.generate_prep_injection()
        assert insight is not None
        assert isinstance(insight, Insight)
        assert "[SENTINEL:MEETING_PREP]" in insight.injectable_text
        assert insight.mode == "coach"
        assert insight.confidence == 0.75

    def test_generate_prep_injection_empty(self, engine, monkeypatch):
        # Novelty 7A reads the global registry and `git log`s every project,
        # which leaks real-world commits into "empty" tests. Stub it.
        monkeypatch.setattr(engine, "predict_topics_from_git", lambda hours=24: [])
        insight = engine.generate_prep_injection()
        assert insight is None


class TestRapportStore:
    @pytest.fixture
    def state_dir(self, tmp_path):
        d = tmp_path / "state"
        d.mkdir()
        return d

    @pytest.fixture
    def store(self, state_dir):
        return RapportStore(state_dir)

    def _seed_rapport(self, store, n=5, declining=False):
        base_time = datetime.now(timezone.utc) - timedelta(days=n)
        for i in range(n):
            if declining:
                # Sharp decline: 0.8 → 0.3 over n meetings
                val = 0.8 - 0.12 * i
                data = {d: max(0.1, val - 0.02 * j) for j, d in enumerate(
                    ["attentiveness", "positivity", "coordination", "symmetry"]
                )}
            else:
                val = 0.6 + 0.02 * i
                data = {d: val for d in
                    ["attentiveness", "positivity", "coordination", "symmetry"]}
            store.record_rapport(
                meeting_name=f"standup-{i}",
                rapport_data=data,
                timestamp=(base_time + timedelta(days=i)).isoformat(),
            )

    def test_record_rapport(self, store, state_dir):
        store.record_rapport("standup-1", {"attentiveness": 0.7, "positivity": 0.8}, "")
        assert store.store_path.exists()
        entries = store.store_path.read_text().splitlines()
        assert len(entries) == 1
        data = json.loads(entries[0])
        assert data["attentiveness"] == 0.7

    def test_get_trend_empty(self, store):
        trend = store.get_trend()
        assert trend["overall_trend"] == 0.0
        assert trend["n_meetings"] == 0

    def test_get_trend_with_data(self, store):
        self._seed_rapport(store, n=5)
        trend = store.get_trend()
        assert trend["n_meetings"] == 5
        assert "dimension_trends" in trend
        assert "attentiveness" in trend["dimension_trends"]

    def test_get_trend_declining_alerts(self, store):
        self._seed_rapport(store, n=5, declining=True)
        trend = store.get_trend()
        # Should generate alerts for declining dimensions
        assert len(trend["alerts"]) > 0

    def test_seasonal_pattern(self, store):
        self._seed_rapport(store, n=7)
        trend = store.get_trend(n_meetings=7)
        assert "seasonal_pattern" in trend

    def test_generate_coaching_injection_no_alerts(self, store):
        self._seed_rapport(store, n=3, declining=False)
        insight = store.generate_coaching_injection()
        # May or may not generate depending on exact values
        # Just verify it doesn't crash
        assert insight is None or isinstance(insight, Insight)

    def test_generate_coaching_injection_with_alerts(self, store):
        self._seed_rapport(store, n=5, declining=True)
        insight = store.generate_coaching_injection()
        if insight:
            assert "[SENTINEL:COACH]" in insight.injectable_text
            assert insight.mode == "coach"

    def test_append_capped_rotation(self, store):
        for i in range(250):
            store.record_rapport(f"meeting-{i}", {"attentiveness": 0.5}, "")
        lines = store.store_path.read_text().splitlines()
        assert len(lines) <= 200
