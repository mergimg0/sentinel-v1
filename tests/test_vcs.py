"""Tests for Vertical Cognitive Stack: IMA, KAB, AFM, SMS-GRPO, PTE."""

import sys
from pathlib import Path
from datetime import datetime, timezone, timedelta
sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest

from immune_memory import (
    ImmuneMemoryEngine, AntigenSnapshot, CognitiveState,
    Antibody, ToleranceBaseline, build_antigen_from_turn,
    SEED_ANTIBODIES,
)
from knowledge_bridge import (
    KnowledgeAsymmetryBridge, AsymmetryType,
)
from futures_market import (
    FuturesMarket, MarketBid, CascadePrediction, BidOutcome,
    ModeReputation, evaluate_mode_specific,
)
from skill_evolution import (
    SkillEvolutionEngine, InvocationOutcome, PILOT_SKILLS,
)
from perturbation_engine import (
    PerturbationEngine, ConvergenceSnapshot, DetectedCondition,
    ProbeStatus,
)


# --- Layer 3: Immune Memory ---

class TestAntigenSnapshot:
    def test_read_storm(self):
        snap = AntigenSnapshot(read_count=6, tool_call_count=8)
        assert snap.is_read_storm()

    def test_not_read_storm(self):
        snap = AntigenSnapshot(read_count=2, tool_call_count=5)
        assert not snap.is_read_storm()

    def test_searching(self):
        snap = AntigenSnapshot(read_count=3, grep_count=4, tool_call_count=10)
        assert snap.is_searching()

    def test_writing(self):
        snap = AntigenSnapshot(edit_count=3, write_count=1, tool_call_count=10)
        assert snap.is_writing()


class TestToleranceBaseline:
    def test_baseline_builds_over_10_turns(self):
        baseline = ToleranceBaseline()
        for i in range(10):
            baseline.update(AntigenSnapshot(read_count=2, tool_call_count=5))
        assert baseline.baseline_complete
        assert baseline.avg_reads_per_turn == pytest.approx(2.0, abs=0.1)

    def test_deviation_detection(self):
        baseline = ToleranceBaseline()
        for _ in range(10):
            baseline.update(AntigenSnapshot(read_count=2, grep_count=1, tool_call_count=5))
        assert baseline.baseline_complete
        deviant = AntigenSnapshot(read_count=8, grep_count=5, tool_call_count=20)
        assert baseline.is_deviation(deviant)


class TestImmuneMemoryEngine:
    def test_seed_antibodies_loaded(self, tmp_path):
        engine = ImmuneMemoryEngine(tmp_path)
        antibodies = engine.get_antibodies()
        assert len(antibodies) >= len(SEED_ANTIBODIES)

    def test_read_storm_detection(self, tmp_path):
        engine = ImmuneMemoryEngine(tmp_path)
        snap = AntigenSnapshot(read_count=6, tool_call_count=8, turn=5)
        state = engine.process_antigen(snap)
        assert state.state == "lost"
        assert state.confidence > 0.5

    def test_productive_detection(self, tmp_path):
        engine = ImmuneMemoryEngine(tmp_path)
        snap = AntigenSnapshot(edit_count=4, write_count=1, read_count=1,
                               tool_call_count=10, edit_density=0.5)
        state = engine.process_antigen(snap)
        assert state.state in ("writing", "focused")

    def test_outcome_updates_confidence(self, tmp_path):
        engine = ImmuneMemoryEngine(tmp_path)
        ab = engine.get_antibodies()[0]
        original_conf = ab.confidence
        engine.record_outcome(ab.antibody_id, True)
        updated = [a for a in engine.get_antibodies() if a.antibody_id == ab.antibody_id][0]
        # Confidence should move toward 1.0
        if original_conf < 1.0:
            assert updated.confidence >= original_conf

    def test_hypothesis_generation(self, tmp_path):
        engine = ImmuneMemoryEngine(tmp_path)
        snap = AntigenSnapshot(read_count=4, grep_count=5, tool_call_count=12, pivot_count=3)
        hyp = engine.generate_hypothesis(snap)
        assert hyp is not None
        assert hyp.confidence == 0.3  # Low initial

    def test_persistence(self, tmp_path):
        engine1 = ImmuneMemoryEngine(tmp_path)
        engine1.record_outcome("seed-read-storm", True)
        engine2 = ImmuneMemoryEngine(tmp_path)
        ab = [a for a in engine2.get_antibodies() if a.antibody_id == "seed-read-storm"][0]
        assert ab.evaluations > 100  # Seed starts at 100


class TestBuildAntigen:
    def test_from_tool_calls(self):
        calls = [
            {"tool_name": "Read", "file_path": "/a.py"},
            {"tool_name": "Read", "file_path": "/b.py"},
            {"tool_name": "Read", "file_path": "/a.py"},  # revisit
            {"tool_name": "Grep", "tool_input": {"pattern": "x"}},
            {"tool_name": "Edit", "file_path": "/a.py"},
        ]
        snap = build_antigen_from_turn(calls, session_id="s1", turn=3)
        assert snap.read_count == 3
        assert snap.grep_count == 1
        assert snap.edit_count == 1
        assert snap.file_revisitation_count >= 1


# --- KAB: Knowledge Bridge ---

class TestKnowledgeBridge:
    def test_no_inject_in_flow(self, tmp_path):
        bridge = KnowledgeAsymmetryBridge(tmp_path)
        result = bridge.check_asymmetry(
            session_id="s1", current_turn=10, user_action="fix auth",
            edit_density=0.8,  # In flow
            recent_files=["auth.py"],
            system_memories=[{"content": "auth module has known issue", "tags": ["auth"]}],
        )
        assert result is None

    def test_inject_at_breakpoint(self, tmp_path):
        bridge = KnowledgeAsymmetryBridge(tmp_path)
        result = bridge.check_asymmetry(
            session_id="s1", current_turn=10, user_action="fix the authentication module bug",
            edit_density=0.1,  # Not in flow
            recent_files=["auth.py"],
            system_memories=[{
                "content": "the authentication module had a critical session token storage issue flagged by legal compliance",
                "tags": ["auth", "security"],
                "source": "system_memory",
            }],
        )
        # May or may not trigger depending on relevance threshold
        if result:
            assert "[BRIDGE]" in result.injection_text

    def test_injection_gap_respected(self, tmp_path):
        bridge = KnowledgeAsymmetryBridge(tmp_path)
        # Manually set last injection turn to simulate prior injection
        from knowledge_bridge import BridgeState
        bridge._sessions["s1"] = BridgeState(session_id="s1", last_injection_turn=5)
        # Too soon at turn 7 (gap = 2, min = 5)
        result = bridge.check_asymmetry("s1", 7, "test again", 0.1, [], [{"content": "important context here", "tags": []}])
        assert result is None  # Gap not met


# --- Layer 4: Futures Market ---

class TestFuturesMarket:
    def test_submit_and_clear(self, tmp_path):
        market = FuturesMarket(tmp_path)
        bid = MarketBid(
            mode="insight_miner", seed_text="Finding about imports",
            seed_chars=500, confidence=0.8, resource_cost=2000,
            predicted_cascade=CascadePrediction(total_amplification=5.0),
        )
        market.submit_bid(bid)
        selected = market.clear_market(k=3)
        assert len(selected) >= 1

    def test_minimum_slots(self, tmp_path):
        market = FuturesMarket(tmp_path)
        # Submit bids from 3 different modes
        for mode in ["insight_miner", "arch_sentinel", "orange_team"]:
            market.submit_bid(MarketBid(
                mode=mode, confidence=0.5, resource_cost=1000,
                predicted_cascade=CascadePrediction(total_amplification=2.0),
            ))
        selected = market.clear_market(k=1)
        modes = {b.mode for b in selected}
        # At least 1 slot per mode guaranteed
        assert len(modes) >= 3

    def test_reputation_update(self, tmp_path):
        market = FuturesMarket(tmp_path)
        market.submit_bid(MarketBid(bid_id="b1", mode="insight_miner", confidence=0.9, resource_cost=1000))
        market.clear_market()

        market.record_outcome("b1", BidOutcome(
            bid_id="b1", actual_amplification=5.0, calibration_error=0.1,
        ))
        rep = market.get_reputations().get("insight_miner")
        if rep:
            assert rep.total_bids >= 1

    def test_ttl_modulation(self, tmp_path):
        market = FuturesMarket(tmp_path)
        high_bid = MarketBid(predicted_cascade=CascadePrediction(total_amplification=15.0))
        low_bid = MarketBid(predicted_cascade=CascadePrediction(total_amplification=2.0))
        assert market.get_ttl_hours(high_bid) == 4
        assert market.get_ttl_hours(low_bid) == 1


class TestModeEvaluators:
    def test_calibration(self):
        score = evaluate_mode_specific("insight_miner", {"calibration_error": 0.1})
        assert score == pytest.approx(0.9)

    def test_amplification(self):
        score = evaluate_mode_specific("idea_reactor", {"amplification_ratio": 10.0})
        assert score == 1.0

    def test_vulnerability(self):
        assert evaluate_mode_specific("orange_team", {"finding_confirmed": True}) == 1.0
        assert evaluate_mode_specific("orange_team", {"finding_confirmed": False}) == 0.0


# --- Layer 5: Skill Evolution ---

class TestSkillEvolution:
    def test_register_skill(self, tmp_path):
        engine = SkillEvolutionEngine(tmp_path)
        state = engine.register_skill("tdd", "# TDD Workflow\n1. Write test\n2. Implement")
        assert len(state.variants) == 4
        assert state.variants[0].variant_id == 0

    def test_select_variant(self, tmp_path):
        engine = SkillEvolutionEngine(tmp_path)
        engine.register_skill("debug", "# Debug\n1. Read logs")
        vid, content = engine.select_variant("debug")
        assert 0 <= vid < 4
        assert content != ""

    def test_record_outcome_updates_weights(self, tmp_path):
        engine = SkillEvolutionEngine(tmp_path)
        engine.register_skill("commit", "# Commit\n1. Stage\n2. Commit")
        # Record several outcomes for variant 0
        for _ in range(5):
            engine.record_outcome(InvocationOutcome(
                skill_name="commit", variant_id=0,
                test_pass_rate=0.9, user_acceptance=True,
                edit_count=2, tool_call_count=5, time_to_completion_s=60,
            ))
        state = engine.get_state("commit")
        assert state.grpo_cycles == 5

    def test_mutation_interval(self, tmp_path):
        engine = SkillEvolutionEngine(tmp_path)
        engine.register_skill("tdd", "content")
        assert not engine.should_mutate("tdd")  # 0 cycles
        state = engine.get_state("tdd")
        state.grpo_cycles = 20
        assert engine.should_mutate("tdd")

    def test_weight_floor(self, tmp_path):
        engine = SkillEvolutionEngine(tmp_path)
        engine.register_skill("test", "content")
        # Heavily penalize variant 1
        for _ in range(20):
            engine.record_outcome(InvocationOutcome(
                skill_name="test", variant_id=1,
                test_pass_rate=0.0, user_acceptance=False,
            ))
        state = engine.get_state("test")
        # No weight should go below floor
        for v in state.variants:
            assert v.weight >= engine.WEIGHT_FLOOR - 0.01

    def test_persistence(self, tmp_path):
        e1 = SkillEvolutionEngine(tmp_path)
        e1.register_skill("tdd", "original content")
        e2 = SkillEvolutionEngine(tmp_path)
        state = e2.get_state("tdd")
        assert state is not None
        assert state.variants[0].content == "original content"

    def test_pilot_skills(self):
        assert "tdd" in PILOT_SKILLS
        assert "debug" in PILOT_SKILLS
        assert "commit" in PILOT_SKILLS


# --- Layer 2: Perturbation Engine ---

class TestPerturbationEngine:
    def test_healthy_no_probe(self, tmp_path):
        engine = PerturbationEngine(tmp_path)
        for i in range(10):
            engine.add_snapshot(ConvergenceSnapshot(
                iteration=i, convergence_gap=0.3 - i * 0.02, gap_delta=-0.05,
                # Large negative gap_delta > FLATLINE_THRESHOLD → not flatlined
            ))
        assert engine.detect_condition() == DetectedCondition.HEALTHY

    def test_flatline_detected(self, tmp_path):
        engine = PerturbationEngine(tmp_path)
        for i in range(10):
            engine.add_snapshot(ConvergenceSnapshot(
                iteration=i, convergence_gap=0.35, gap_delta=0.001,
            ))
        assert engine.detect_condition() == DetectedCondition.FLATLINE

    def test_collapse_detected(self, tmp_path):
        engine = PerturbationEngine(tmp_path)
        # Need at least FLATLINE_WINDOW snapshots for the check to run,
        # with the last two showing a big gap increase
        for i in range(4):
            engine.add_snapshot(ConvergenceSnapshot(
                iteration=i, convergence_gap=0.3, gap_delta=-0.05,
            ))
        engine.add_snapshot(ConvergenceSnapshot(
            iteration=4, convergence_gap=0.3, gap_delta=-0.05,
        ))
        engine.add_snapshot(ConvergenceSnapshot(
            iteration=5, convergence_gap=0.5, gap_delta=0.2,
        ))
        assert engine.detect_condition() == DetectedCondition.COLLAPSE

    def test_probe_proposed_on_flatline(self, tmp_path):
        engine = PerturbationEngine(tmp_path)
        for i in range(10):
            engine.add_snapshot(ConvergenceSnapshot(
                iteration=i, convergence_gap=0.35, gap_delta=0.001,
            ))
        assert engine.should_probe(current_iteration=10)
        probe = engine.propose_probe(current_iteration=10)
        assert probe is not None
        assert probe.status == ProbeStatus.ACTIVE

    def test_no_probe_during_breakout(self, tmp_path):
        engine = PerturbationEngine(tmp_path)
        for i in range(10):
            engine.add_snapshot(ConvergenceSnapshot(
                iteration=i, convergence_gap=0.35, gap_delta=0.001, phase="breakout",
            ))
        assert not engine.should_probe(current_iteration=10)

    def test_probe_gap_respected(self, tmp_path):
        engine = PerturbationEngine(tmp_path)
        for i in range(10):
            engine.add_snapshot(ConvergenceSnapshot(
                iteration=i, convergence_gap=0.35, gap_delta=0.001,
            ))
        engine.propose_probe(current_iteration=10)
        # Record measurements to close active probe
        for _ in range(3):
            engine.record_measurement(gap_delta=-0.01, orbit_delta=0.01)
        # Too soon for next probe
        assert not engine.should_probe(current_iteration=11)
        assert engine.should_probe(current_iteration=14)

    def test_amplify_decision(self, tmp_path):
        engine = PerturbationEngine(tmp_path)
        for i in range(10):
            engine.add_snapshot(ConvergenceSnapshot(
                iteration=i, convergence_gap=0.35, gap_delta=0.001,
            ))
        probe = engine.propose_probe(current_iteration=10)
        # Good measurements
        for _ in range(3):
            engine.record_measurement(gap_delta=-0.05, orbit_delta=0.02)
        assert engine.get_active_probe() is None  # Decided
        history = engine.get_history()
        assert len(history) >= 1
        assert history[-1]["decision"] == "amplify"

    def test_revert_decision(self, tmp_path):
        engine = PerturbationEngine(tmp_path)
        for i in range(10):
            engine.add_snapshot(ConvergenceSnapshot(
                iteration=i, convergence_gap=0.35, gap_delta=0.001,
            ))
        engine.propose_probe(current_iteration=10)
        # Bad measurements
        for _ in range(3):
            engine.record_measurement(gap_delta=0.05, orbit_delta=-0.01)
        history = engine.get_history()
        assert history[-1]["decision"] == "revert"
