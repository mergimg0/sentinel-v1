"""Tests for Phase 4 predicted novelties (7A, 7C-7H)."""

import json
import pytest
from datetime import datetime, timedelta, timezone

from meeting_prep import MeetingPrepEngine
from meeting_forecast import MeetingQualityForecaster
from knowledge_graph import MeetingKnowledgeGraph
from rapport_store import RapportStore
from speaker_model import SpeakerAccuracyModel
from meeting_test_prioritization import MeetingTestPrioritizer


class TestPredictTopicsFromGit:
    """Novelty 7A: Predictive meeting prep from git activity."""

    def test_predict_topics_from_git_no_registry(self, tmp_path):
        engine = MeetingPrepEngine(tmp_path)
        result = engine.predict_topics_from_git(hours=24)
        assert isinstance(result, list)

    def test_predict_topics_includes_git_source(self, tmp_path):
        engine = MeetingPrepEngine(tmp_path)
        predictions = engine.predict_topics()
        # Should not crash even with no data
        assert isinstance(predictions, list)


class TestMeetingQualityForecaster:
    """Novelty 7C: Meeting quality forecasting."""

    @pytest.fixture
    def state_dir(self, tmp_path):
        d = tmp_path / "state"
        d.mkdir()
        return d

    def _seed_meetings(self, state_dir, n=10, trajectory="rising"):
        path = state_dir / "forgestream_meetings.jsonl"
        base = datetime.now(timezone.utc) - timedelta(days=n)
        with path.open("w") as f:
            for i in range(n):
                if trajectory == "rising":
                    e = 0.4 + 0.04 * i
                elif trajectory == "falling":
                    e = 0.8 - 0.03 * i
                else:
                    e = 0.6
                f.write(json.dumps({
                    "e_meso": round(e, 4),
                    "claim_count": 3 + i,
                    "timestamp": (base + timedelta(days=i)).isoformat(),
                    "meeting_name": f"standup-{i}",
                }) + "\n")

    def test_predict_with_no_data(self, state_dir):
        forecaster = MeetingQualityForecaster(state_dir)
        result = forecaster.predict_next_e_meso()
        assert result["predicted_e_meso"] == 0.5
        assert result["n_meetings"] < 3

    def test_predict_rising_trajectory(self, state_dir):
        self._seed_meetings(state_dir, n=10, trajectory="rising")
        forecaster = MeetingQualityForecaster(state_dir)
        result = forecaster.predict_next_e_meso()
        assert result["predicted_e_meso"] > 0.5
        assert result["n_meetings"] == 10
        assert "trajectory_slope" in result["factors"]
        assert result["factors"]["trajectory_slope"] > 0

    def test_predict_falling_trajectory(self, state_dir):
        self._seed_meetings(state_dir, n=10, trajectory="falling")
        forecaster = MeetingQualityForecaster(state_dir)
        result = forecaster.predict_next_e_meso()
        assert result["factors"]["trajectory_slope"] < 0

    def test_confidence_interval(self, state_dir):
        self._seed_meetings(state_dir, n=10)
        forecaster = MeetingQualityForecaster(state_dir)
        result = forecaster.predict_next_e_meso()
        ci = result["confidence_interval"]
        assert ci[0] <= result["predicted_e_meso"] <= ci[1]
        assert 0 <= ci[0] <= 1
        assert 0 <= ci[1] <= 1

    def test_day_effect(self, state_dir):
        self._seed_meetings(state_dir, n=7)
        forecaster = MeetingQualityForecaster(state_dir)
        result = forecaster.predict_next_e_meso()
        assert "day_effect" in result["factors"]


class TestMeetingKnowledgeGraph:
    """Novelty 7E: Cross-meeting knowledge graph."""

    @pytest.fixture
    def state_dir(self, tmp_path):
        d = tmp_path / "state"
        d.mkdir()
        return d

    @pytest.fixture
    def graph(self, state_dir):
        return MeetingKnowledgeGraph(state_dir)

    def test_add_claim(self, graph):
        node_id = graph.add_claim(
            "The database has proper indexes", "speaker-1", "standup-1", 0.9
        )
        assert node_id.startswith("claim-")
        exported = graph.export_for_d3()
        assert len(exported["nodes"]) == 1

    def test_related_claims_linked(self, graph):
        graph.add_claim("database indexes are optimized", "s1", "m1", 0.8)
        graph.add_claim("database indexes need tuning", "s2", "m2", 0.8)
        exported = graph.export_for_d3()
        assert len(exported["nodes"]) == 2
        # Should have a "relates" link due to keyword overlap
        relates = [l for l in exported["links"] if l["type"] == "relates"]
        assert len(relates) >= 1

    def test_add_contradiction(self, graph):
        cid = graph.add_claim("API handles 10k RPS", "s1", "m1", 0.9)
        graph.add_contradiction("Load test shows only 2k RPS", cid, "m2")
        exported = graph.export_for_d3()
        contras = [l for l in exported["links"] if l["type"] == "contradicts"]
        assert len(contras) == 1

    def test_add_verification(self, graph):
        cid = graph.add_claim("Auth uses JWT", "s1", "m1", 0.8)
        graph.add_verification("Confirmed JWT in auth.py", cid, 0.95)
        exported = graph.export_for_d3()
        supports = [l for l in exported["links"] if l["type"] == "supports"]
        assert len(supports) == 1

    def test_query_unresolved(self, graph):
        cid1 = graph.add_claim("Claim A", "s1", "m1", 0.8)
        graph.add_claim("Claim B", "s2", "m2", 0.8)
        graph.add_verification("Verified A", cid1, 0.9)
        unresolved = graph.query_unresolved()
        # cid1 is resolved, only Claim B should be unresolved
        assert len(unresolved) == 1
        assert unresolved[0]["text"] == "Claim B"

    def test_query_hotspots(self, graph):
        cid = graph.add_claim("Hot topic database", "s1", "m1", 0.9)
        graph.add_contradiction("Not true about database", cid, "m2")
        graph.add_verification("Partially confirmed database", cid, 0.7)
        hotspots = graph.query_hotspots()
        assert len(hotspots) >= 1
        assert hotspots[0]["id"] == cid

    def test_eviction_at_cap(self, state_dir):
        graph = MeetingKnowledgeGraph(state_dir)
        # Add more than 300 nodes
        for i in range(310):
            graph.add_claim(f"Unique claim number {i} about topic {i}", f"s{i}", f"m{i}", 0.5)
        exported = graph.export_for_d3()
        assert len(exported["nodes"]) <= 300

    def test_export_for_d3_format(self, graph):
        graph.add_claim("Test claim", "s1", "m1", 0.8)
        data = graph.export_for_d3()
        assert "nodes" in data
        assert "links" in data
        assert isinstance(data["nodes"], list)
        assert isinstance(data["links"], list)


class TestCoachingHeuristics:
    """Novelty 7G: Automated coaching rules."""

    def test_coaching_rules_with_decline(self, tmp_path):
        store = RapportStore(tmp_path)
        trend = {
            "overall_trend": -0.08,
            "n_meetings": 5,
            "dimension_trends": {
                "attentiveness": {"slope": -0.12, "n_points": 5},
                "positivity": {"slope": 0.01, "n_points": 5},
            },
            "seasonal_pattern": {"monday": 0.4, "thursday": 0.7},
        }
        suggestions = store._apply_coaching_rules(trend)
        assert len(suggestions) >= 1
        # Should suggest something about attentiveness or overall decline
        assert any("declining" in s.lower() or "attentiveness" in s.lower() for s in suggestions)

    def test_coaching_rules_day_effect(self, tmp_path):
        store = RapportStore(tmp_path)
        trend = {
            "overall_trend": 0.0,
            "n_meetings": 5,
            "dimension_trends": {},
            "seasonal_pattern": {"monday": 0.3, "friday": 0.8},
        }
        suggestions = store._apply_coaching_rules(trend)
        assert any("monday" in s.lower() or "friday" in s.lower() for s in suggestions)


class TestMeetingTestPrioritizer:
    """Novelty 7H: Meeting-driven test prioritization."""

    def test_extract_code_areas(self):
        prioritizer = MeetingTestPrioritizer("/tmp")
        claims = [
            {"text": "The auth.py module handles JWT validation"},
            {"text": "We use config.py for all settings"},
        ]
        areas = prioritizer.extract_code_areas(claims)
        assert "auth.py" in areas
        assert "config.py" in areas

    def test_extract_code_areas_with_functions(self):
        prioritizer = MeetingTestPrioritizer("/tmp")
        claims = [{"text": "The validate_token() function needs fixing"}]
        areas = prioritizer.extract_code_areas(claims)
        assert "validate_token" in areas

    def test_extract_empty_claims(self):
        prioritizer = MeetingTestPrioritizer("/tmp")
        areas = prioritizer.extract_code_areas([])
        assert areas == []

    def test_generate_injection_no_areas(self):
        prioritizer = MeetingTestPrioritizer("/tmp")
        result = prioritizer.generate_test_injection([{"text": "things are slow"}])
        assert result is None

    def test_speaker_engagement_7d(self, tmp_path):
        """Novelty 7D: Speaker engagement metrics (aggregate only)."""
        model = SpeakerAccuracyModel(tmp_path)
        model.record_engagement("s1", "claim", "m1")
        model.record_engagement("s1", "claim", "m2")
        model.record_engagement("s1", "seed", "m2")
        model.record_engagement("s1", "question", "m3")
        engagement = model.get_engagement("s1")
        assert engagement["total_events"] == 4
        assert engagement["claim_rate"] == 0.5
