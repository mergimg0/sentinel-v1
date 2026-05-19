"""Tests for V3 Phase 2: S1 Hedged Analysis Engine, S2 Cognitive Memory Graph."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
from datetime import datetime, timezone, timedelta

from hedged_engine import (
    HedgedAnalysisEngine, ModeResponse, SynthesisType,
    DispatchStatus, _jaccard_similarity, _detect_negation_conflict,
)
from memory_graph import (
    MemoryFinding, GraphEdge, EdgeType, MemoryGraphDB,
    CognitiveMemoryGraph, MemoryQueryRequest, QueryIntent,
    compute_activation, update_q_value, prune_candidates,
    StageMetaLearner, PipelineStage, StageDecision,
    migrate_context_entry,
)


# --- S1: Hedged Analysis Engine ---

class TestHedgedEngine:
    def test_dispatch_creates_tracking(self):
        engine = HedgedAnalysisEngine()
        dispatch = engine.dispatch("evt1", ["pf", "ot", "im"])
        assert dispatch.status == DispatchStatus.DISPATCHED
        assert len(dispatch.mode_targets) == 3

    def test_collect_all_completes(self):
        engine = HedgedAnalysisEngine()
        dispatch = engine.dispatch("evt1", ["pf", "ot"])
        engine.collect_response(dispatch.dispatch_id, ModeResponse(
            dispatch_id=dispatch.dispatch_id, mode="pf",
            insight_text="Finding A", confidence=0.8,
        ))
        complete = engine.collect_response(dispatch.dispatch_id, ModeResponse(
            dispatch_id=dispatch.dispatch_id, mode="ot",
            insight_text="Finding B", confidence=0.9,
        ))
        assert complete

    def test_early_exit(self):
        engine = HedgedAnalysisEngine(hedged_config={"early_exit_confidence": 0.95})
        dispatch = engine.dispatch("evt1", ["pf", "ot", "im"])
        complete = engine.collect_response(dispatch.dispatch_id, ModeResponse(
            dispatch_id=dispatch.dispatch_id, mode="pf",
            insight_text="High confidence finding", confidence=0.97,
            response_time_ms=800,
        ))
        assert complete
        assert dispatch.early_exit_triggered

    def test_synthesize_passthrough(self):
        engine = HedgedAnalysisEngine()
        dispatch = engine.dispatch("evt1", ["pf"])
        engine.collect_response(dispatch.dispatch_id, ModeResponse(
            dispatch_id=dispatch.dispatch_id, mode="pf",
            insight_text="Single finding", confidence=0.85,
        ))
        result = engine.synthesize(dispatch.dispatch_id)
        assert result.synthesis_type == SynthesisType.PASSTHROUGH
        assert result.total_confidence == 0.85
        assert "Single finding" in result.synthesized_text

    def test_synthesize_conflict(self):
        engine = HedgedAnalysisEngine()
        dispatch = engine.dispatch("evt1", ["as", "ot"])
        engine.collect_response(dispatch.dispatch_id, ModeResponse(
            dispatch_id=dispatch.dispatch_id, mode="as",
            insight_text="auth.py is safe, no injection risk",
            confidence=0.8,
        ))
        engine.collect_response(dispatch.dispatch_id, ModeResponse(
            dispatch_id=dispatch.dispatch_id, mode="ot",
            insight_text="auth.py has SQL injection at line 78",
            confidence=0.9,
        ))
        result = engine.synthesize(dispatch.dispatch_id)
        assert result.synthesis_type == SynthesisType.CONFLICT
        assert result.total_confidence >= min(0.8, 0.9)
        assert "as" in result.synthesized_text or "ot" in result.synthesized_text

    def test_synthesize_complementary(self):
        engine = HedgedAnalysisEngine()
        dispatch = engine.dispatch("evt1", ["as", "te"])
        engine.collect_response(dispatch.dispatch_id, ModeResponse(
            dispatch_id=dispatch.dispatch_id, mode="as",
            insight_text="Architecture uses clean layering pattern",
            confidence=0.7,
        ))
        engine.collect_response(dispatch.dispatch_id, ModeResponse(
            dispatch_id=dispatch.dispatch_id, mode="te",
            insight_text="Token usage is 40% above baseline for this module",
            confidence=0.8,
        ))
        result = engine.synthesize(dispatch.dispatch_id)
        assert result.synthesis_type == SynthesisType.COMPLEMENTARY
        assert result.total_confidence >= 0.8

    def test_synthesize_no_responses_raises(self):
        engine = HedgedAnalysisEngine()
        with pytest.raises(ValueError):
            engine.synthesize("nonexistent")

    def test_jaccard_similarity(self):
        assert _jaccard_similarity("circular import in X at line 42",
                                   "circular dependency detected in X at line 42") > 0.4
        assert _jaccard_similarity("auth is safe", "database needs indexing") < 0.2

    def test_negation_conflict_detection(self):
        assert _detect_negation_conflict("auth.py is safe", "auth.py has vulnerability")
        assert not _detect_negation_conflict("auth.py imports json", "config.py imports yaml")


# --- S2: Cognitive Memory Graph ---

class TestMemoryGraphDB:
    def test_create_and_get(self, tmp_path):
        db = MemoryGraphDB(tmp_path / "test.db")
        finding = MemoryFinding(id="f1", mode="as", content="Test finding", confidence=0.9)
        db.upsert_finding(finding)
        loaded = db.get_finding("f1")
        assert loaded is not None
        assert loaded.content == "Test finding"
        assert loaded.confidence == 0.9
        db.close()

    def test_list_by_mode(self, tmp_path):
        db = MemoryGraphDB(tmp_path / "test.db")
        db.upsert_finding(MemoryFinding(id="f1", mode="as", content="A", confidence=0.5))
        db.upsert_finding(MemoryFinding(id="f2", mode="ot", content="B", confidence=0.6))
        db.upsert_finding(MemoryFinding(id="f3", mode="as", content="C", confidence=0.7))
        results = db.list_findings(mode="as")
        assert len(results) == 2
        db.close()

    def test_edge_crud(self, tmp_path):
        db = MemoryGraphDB(tmp_path / "test.db")
        db.upsert_finding(MemoryFinding(id="f1", mode="as", content="A"))
        db.upsert_finding(MemoryFinding(id="f2", mode="as", content="B"))
        edge = GraphEdge(source_id="f1", target_id="f2", edge_type=EdgeType.REFERENCE)
        db.upsert_edge(edge)
        edges = db.get_edges("f1")
        assert len(edges) == 1
        assert edges[0].edge_type == EdgeType.REFERENCE
        db.close()

    def test_access_tracking(self, tmp_path):
        db = MemoryGraphDB(tmp_path / "test.db")
        db.upsert_finding(MemoryFinding(id="f1", mode="as", content="A"))
        db.record_access("f1")
        db.record_access("f1")
        f = db.get_finding("f1")
        assert f.access_count == 2
        db.close()

    def test_q_value_update(self, tmp_path):
        db = MemoryGraphDB(tmp_path / "test.db")
        db.upsert_finding(MemoryFinding(id="f1", mode="as", content="A", q_value=0.5))
        db.update_q_value("f1", 0.75)
        f = db.get_finding("f1")
        assert f.q_value == pytest.approx(0.75)
        db.close()


class TestActivation:
    def test_more_access_higher_activation(self):
        now = datetime.now(timezone.utc)
        f_high = MemoryFinding(id="h", access_count=10, last_accessed_at=now - timedelta(minutes=1))
        f_low = MemoryFinding(id="l", access_count=1, last_accessed_at=now - timedelta(minutes=1))
        assert compute_activation(f_high, now) > compute_activation(f_low, now)

    def test_core_decays_slower(self):
        now = datetime.now(timezone.utc)
        hour_ago = now - timedelta(hours=1)
        f_core = MemoryFinding(id="c", decay_zone="core", access_count=5, last_accessed_at=hour_ago)
        f_eph = MemoryFinding(id="e", decay_zone="ephemeral", access_count=5, last_accessed_at=hour_ago)
        assert compute_activation(f_core, now) > compute_activation(f_eph, now)


class TestQValue:
    def test_convergence_toward_reward(self):
        f = MemoryFinding(q_value=0.5)
        q1 = update_q_value(f, 1.0)  # 0.5 + 0.1*(1.0-0.5) = 0.55
        assert q1 == pytest.approx(0.55)

    def test_bounded(self):
        f = MemoryFinding(q_value=0.99)
        q = update_q_value(f, 1.0)
        assert q <= 1.0
        f2 = MemoryFinding(q_value=0.01)
        q2 = update_q_value(f2, -0.5)
        assert q2 >= 0.0


class TestStageMetaLearner:
    def test_essential_stages_always_run(self):
        learner = StageMetaLearner()
        learner.query_count = 100  # Past exploration
        features = [0.0] * 8
        assert learner.decide(PipelineStage.BM25, features) == StageDecision.RUN
        assert learner.decide(PipelineStage.PAGERANK, features) == StageDecision.RUN

    def test_exploration_phase_always_run(self):
        learner = StageMetaLearner()
        learner.query_count = 10  # Still exploring
        features = [0.0] * 8
        assert learner.decide(PipelineStage.WARMTH, features) == StageDecision.RUN

    def test_update_increments_count(self):
        learner = StageMetaLearner()
        features = [1.0] * 8
        learner.update(PipelineStage.WARMTH, features, 1.0)
        assert learner.query_count == 1


class TestPruneCandidates:
    def test_prune_low_activation(self):
        findings = [
            MemoryFinding(id="f1", activation=-10.0),
            MemoryFinding(id="f2", activation=2.0),
        ]
        prunable = prune_candidates(findings, set(), activation_threshold=-5.0)
        assert "f1" in prunable
        assert "f2" not in prunable

    def test_articulation_points_protected(self):
        findings = [MemoryFinding(id="f1", activation=-10.0)]
        prunable = prune_candidates(findings, {"f1"}, activation_threshold=-5.0)
        assert "f1" not in prunable


class TestMigration:
    def test_migrate_context_entry(self):
        entry = {
            "entry_id": "e1",
            "mode": "as",
            "content": "Test content",
            "confidence": 0.8,
            "tags": ["test"],
            "ts": "2026-04-12T10:00:00+00:00",
        }
        finding = migrate_context_entry(entry)
        assert finding.id == "e1"
        assert finding.mode == "as"
        assert finding.q_value == 0.5  # Exploration default


class TestCognitiveMemoryGraph:
    def test_end_to_end_query(self, tmp_path):
        graph = CognitiveMemoryGraph(tmp_path)
        graph.add_finding(MemoryFinding(
            id="f1", mode="as", content="circular import in auth module",
            confidence=0.9, entry_type="observation",
        ))
        graph.add_finding(MemoryFinding(
            id="f2", mode="ot", content="SQL injection in user query",
            confidence=0.85, entry_type="learning",
        ))

        response = graph.query(MemoryQueryRequest(query="import auth", k=5))
        assert len(response.results) > 0
        assert response.latency_ms >= 0
        assert "fusion" in response.stages_run
        graph.close()

    def test_cooccurrence_tracking(self, tmp_path):
        graph = CognitiveMemoryGraph(tmp_path)
        graph.add_finding(MemoryFinding(id="a", mode="as", content="A"))
        graph.add_finding(MemoryFinding(id="b", mode="as", content="B"))
        graph.record_cooccurrence("a", "b")
        graph.record_cooccurrence("a", "b")
        edges = graph._db.get_edges("a")
        cooc = [e for e in edges if e.edge_type == EdgeType.COOCCURRENCE]
        assert len(cooc) == 1
        assert cooc[0].cooccurrence_count == 2
        graph.close()

    def test_reward_finding(self, tmp_path):
        graph = CognitiveMemoryGraph(tmp_path)
        graph.add_finding(MemoryFinding(id="f1", mode="as", content="test", q_value=0.5))
        graph.reward_finding("f1", "adoption")
        f = graph._db.get_finding("f1")
        assert f.q_value > 0.5
        graph.close()
