"""Tests for evaluator bridge — trajectory→training example conversion.

Validates that EvaluatorBridge correctly converts GRPOTrajectory orbit points
into neural training examples via neural_training_pipeline.py:record_training_example().
"""

import json

import pytest

from evaluator_bridge import EvaluatorBridge
from sandbox import GRPOTrajectory, InjectionImpact
from neural_training_pipeline import NeuralTrainingPipeline
from state import StateManager
import config


# --- Fixtures ---

@pytest.fixture
def bridge(tmp_path):
    sm = StateManager(state_dir=tmp_path)
    return EvaluatorBridge(state_dir=tmp_path)


@pytest.fixture
def pipeline(tmp_path):
    return NeuralTrainingPipeline(state_dir=tmp_path)


# --- trajectory_to_examples ---

class TestTrajectoryToExamples:
    def test_converts_orbit_to_examples(self, bridge, tmp_path):
        traj = GRPOTrajectory(
            mode="arch_sentinel", iterations=5,
            orbit=[0.4, 0.55, 0.6, 0.45, 0.7],
            phases=["accumulate", "accumulate", "disrupt", "breakout", "accumulate"],
            convergence_gap=0.3,
        )
        count = bridge.trajectory_to_examples(traj, baseline_score=0.5)
        assert count == 5

        pipeline = NeuralTrainingPipeline(state_dir=tmp_path)
        examples = pipeline.read_all_examples()
        assert len(examples) == 5

    def test_adopted_label_from_baseline(self, bridge, tmp_path):
        traj = GRPOTrajectory(
            mode="arch_sentinel", iterations=3,
            orbit=[0.3, 0.6, 0.8],
            phases=["accumulate", "disrupt", "breakout"],
            convergence_gap=0.2,
        )
        bridge.trajectory_to_examples(traj, baseline_score=0.5)

        pipeline = NeuralTrainingPipeline(state_dir=tmp_path)
        examples = pipeline.read_all_examples()
        # orbit[0]=0.3 < 0.5 → not adopted
        assert examples[0]["adopted"] is False
        # orbit[1]=0.6 > 0.5 → adopted
        assert examples[1]["adopted"] is True
        # orbit[2]=0.8 > 0.5 → adopted
        assert examples[2]["adopted"] is True

    def test_mode_propagated(self, bridge, tmp_path):
        traj = GRPOTrajectory(
            mode="prompt_forge", iterations=2,
            orbit=[0.5, 0.6], phases=["accumulate", "disrupt"],
            convergence_gap=0.4,
        )
        bridge.trajectory_to_examples(traj)

        pipeline = NeuralTrainingPipeline(state_dir=tmp_path)
        for ex in pipeline.read_all_examples():
            assert ex["mode"] == "prompt_forge"

    def test_phase_used_as_category(self, bridge, tmp_path):
        traj = GRPOTrajectory(
            mode="arch_sentinel", iterations=3,
            orbit=[0.5, 0.6, 0.7],
            phases=["accumulate", "disrupt", "breakout"],
            convergence_gap=0.3,
        )
        bridge.trajectory_to_examples(traj)

        pipeline = NeuralTrainingPipeline(state_dir=tmp_path)
        examples = pipeline.read_all_examples()
        assert examples[0]["category"] == "accumulate"
        assert examples[1]["category"] == "disrupt"
        assert examples[2]["category"] == "breakout"

    def test_missing_phases_uses_unknown(self, bridge, tmp_path):
        traj = GRPOTrajectory(
            mode="arch_sentinel", iterations=3,
            orbit=[0.5, 0.6, 0.7],
            phases=["accumulate"],  # Only 1 phase for 3 orbit points
            convergence_gap=0.3,
        )
        bridge.trajectory_to_examples(traj)

        pipeline = NeuralTrainingPipeline(state_dir=tmp_path)
        examples = pipeline.read_all_examples()
        assert examples[0]["category"] == "accumulate"
        assert examples[1]["category"] == "unknown"
        assert examples[2]["category"] == "unknown"

    def test_custom_injection_text(self, bridge, tmp_path):
        traj = GRPOTrajectory(
            mode="arch_sentinel", iterations=2,
            orbit=[0.5, 0.6], phases=["a", "b"],
            convergence_gap=0.4,
        )
        bridge.trajectory_to_examples(traj, injection_text="Custom injection")

        pipeline = NeuralTrainingPipeline(state_dir=tmp_path)
        for ex in pipeline.read_all_examples():
            assert ex["injection"] == "Custom injection"

    def test_default_injection_text_format(self, bridge, tmp_path):
        traj = GRPOTrajectory(
            mode="arch_sentinel", iterations=2,
            orbit=[0.5, 0.6], phases=["a", "b"],
            convergence_gap=0.4,
        )
        bridge.trajectory_to_examples(traj)

        pipeline = NeuralTrainingPipeline(state_dir=tmp_path)
        examples = pipeline.read_all_examples()
        assert "GRPO iter 0" in examples[0]["injection"]
        assert "arch_sentinel" in examples[0]["injection"]

    def test_response_quality_matches_orbit(self, bridge, tmp_path):
        traj = GRPOTrajectory(
            mode="arch_sentinel", iterations=3,
            orbit=[0.42, 0.67, 0.89], phases=["a", "b", "c"],
            convergence_gap=0.11,
        )
        bridge.trajectory_to_examples(traj)

        pipeline = NeuralTrainingPipeline(state_dir=tmp_path)
        examples = pipeline.read_all_examples()
        assert abs(examples[0]["response_quality"] - 0.42) < 1e-6
        assert abs(examples[1]["response_quality"] - 0.67) < 1e-6
        assert abs(examples[2]["response_quality"] - 0.89) < 1e-6

    def test_empty_orbit(self, bridge, tmp_path):
        traj = GRPOTrajectory(
            mode="arch_sentinel", iterations=0,
            orbit=[], phases=[], convergence_gap=1.0,
        )
        count = bridge.trajectory_to_examples(traj)
        assert count == 0

    def test_explicit_is_false(self, bridge, tmp_path):
        traj = GRPOTrajectory(
            mode="arch_sentinel", iterations=2,
            orbit=[0.5, 0.6], phases=["a", "b"],
            convergence_gap=0.4,
        )
        bridge.trajectory_to_examples(traj)

        pipeline = NeuralTrainingPipeline(state_dir=tmp_path)
        for ex in pipeline.read_all_examples():
            assert ex["explicit"] is False


# --- injection_impact_to_examples ---

class TestInjectionImpactToExamples:
    def test_converts_impact_trajectory(self, bridge, tmp_path):
        baseline_traj = GRPOTrajectory(
            mode="arch_sentinel", iterations=3,
            orbit=[0.5, 0.52, 0.54], phases=["a", "a", "a"],
            convergence_gap=0.46, final_score=0.54,
        )
        impact_traj = GRPOTrajectory(
            mode="arch_sentinel", iterations=3,
            orbit=[0.5, 0.58, 0.65], phases=["a", "d", "b"],
            convergence_gap=0.35, final_score=0.65,
        )
        impact = InjectionImpact(
            insight_id="test-imp", mode="arch_sentinel",
            quality_delta=0.11, convergence_delta=0.11,
            trajectory=impact_traj, baseline_trajectory=baseline_traj,
        )
        count = bridge.injection_impact_to_examples(impact, injection_text="Test fix")
        assert count == 3  # 3 orbit points in impact trajectory

    def test_baseline_score_from_baseline_trajectory(self, bridge, tmp_path):
        baseline_traj = GRPOTrajectory(
            mode="arch_sentinel", iterations=2,
            orbit=[0.5, 0.55], phases=["a", "a"],
            convergence_gap=0.45, final_score=0.55,
        )
        impact_traj = GRPOTrajectory(
            mode="arch_sentinel", iterations=2,
            orbit=[0.4, 0.7], phases=["a", "b"],
            convergence_gap=0.3, final_score=0.7,
        )
        impact = InjectionImpact(
            insight_id="x", mode="arch_sentinel",
            quality_delta=0.15,
            trajectory=impact_traj, baseline_trajectory=baseline_traj,
        )
        bridge.injection_impact_to_examples(impact)

        pipeline = NeuralTrainingPipeline(state_dir=tmp_path)
        examples = pipeline.read_all_examples()
        # baseline_score = baseline_traj.final_score = 0.55
        # orbit[0] = 0.4 < 0.55 → not adopted
        assert examples[0]["adopted"] is False
        # orbit[1] = 0.7 > 0.55 → adopted
        assert examples[1]["adopted"] is True

    def test_none_trajectory_returns_zero(self, bridge):
        impact = InjectionImpact(
            insight_id="x", mode="arch_sentinel",
            quality_delta=0.0, trajectory=None, baseline_trajectory=None,
        )
        count = bridge.injection_impact_to_examples(impact)
        assert count == 0
