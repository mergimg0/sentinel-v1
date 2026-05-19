"""Tests for neural cutover manager — shadow mode, A/B split, phase transitions.

Validates CutoverState state machine (Shadow → AB Test → Primary),
concordance EMA, AB win tracking, model retrain reset, and persistence.
"""

import json

import pytest

from neural_cutover import CutoverPhase, CutoverState, NeuralCutoverManager
import config


# --- CutoverPhase Enum ---

class TestCutoverPhase:
    def test_enum_values(self):
        assert CutoverPhase.SHADOW == "shadow"
        assert CutoverPhase.AB_TEST == "ab_test"
        assert CutoverPhase.PRIMARY == "primary"

    def test_from_string(self):
        assert CutoverPhase("shadow") == CutoverPhase.SHADOW
        assert CutoverPhase("ab_test") == CutoverPhase.AB_TEST
        assert CutoverPhase("primary") == CutoverPhase.PRIMARY


# --- CutoverState Logic ---

class TestCutoverState:
    def test_defaults(self):
        cs = CutoverState()
        assert cs.phase == CutoverPhase.SHADOW
        assert cs.shadow_concordance == 0.0
        assert cs.shadow_iterations == 0
        assert cs.ab_test_neural_wins == 0
        assert cs.ab_test_heuristic_wins == 0
        assert cs.model_version == ""

    def test_shadow_does_not_advance_early(self):
        cs = CutoverState(shadow_iterations=10, shadow_concordance=0.9)
        assert not cs.should_advance()  # Need 50 iterations

    def test_shadow_does_not_advance_low_concordance(self):
        cs = CutoverState(shadow_iterations=60, shadow_concordance=0.5)
        assert not cs.should_advance()  # Need 0.7 concordance

    def test_shadow_advances_when_ready(self):
        cs = CutoverState(shadow_iterations=50, shadow_concordance=0.75)
        assert cs.should_advance()

    def test_ab_test_does_not_advance_early(self):
        cs = CutoverState(
            phase=CutoverPhase.AB_TEST,
            ab_test_neural_wins=40, ab_test_heuristic_wins=10,
        )
        assert not cs.should_advance()  # Need 100 total iterations

    def test_ab_test_does_not_advance_low_win_rate(self):
        cs = CutoverState(
            phase=CutoverPhase.AB_TEST,
            ab_test_neural_wins=50, ab_test_heuristic_wins=60,
        )
        assert not cs.should_advance()  # Neural win rate < 55%

    def test_ab_test_advances_when_ready(self):
        cs = CutoverState(
            phase=CutoverPhase.AB_TEST,
            ab_test_neural_wins=60, ab_test_heuristic_wins=40,
        )
        assert cs.should_advance()  # 60% win rate >= 55%

    def test_primary_never_advances(self):
        cs = CutoverState(phase=CutoverPhase.PRIMARY)
        assert not cs.should_advance()

    def test_use_neural_shadow_always_false(self):
        cs = CutoverState(phase=CutoverPhase.SHADOW)
        # Shadow mode never uses neural
        results = [cs.use_neural_this_iteration() for _ in range(20)]
        assert all(r is False for r in results)

    def test_use_neural_primary_always_true(self):
        cs = CutoverState(phase=CutoverPhase.PRIMARY)
        results = [cs.use_neural_this_iteration() for _ in range(20)]
        assert all(r is True for r in results)

    def test_use_neural_ab_test_mixed(self):
        """AB test should use neural roughly 50% of the time."""
        import random
        random.seed(42)
        cs = CutoverState(phase=CutoverPhase.AB_TEST)
        results = [cs.use_neural_this_iteration() for _ in range(1000)]
        ratio = sum(results) / len(results)
        assert 0.4 <= ratio <= 0.6, f"AB test ratio {ratio:.2f} not near 50%"


# --- NeuralCutoverManager ---

class TestNeuralCutoverManager:
    @pytest.fixture
    def mgr(self, tmp_path):
        return NeuralCutoverManager(state_dir=tmp_path)

    def test_initial_state_is_shadow(self, mgr):
        assert mgr.state.phase == CutoverPhase.SHADOW
        assert mgr.state.shadow_iterations == 0

    def test_persistence_round_trip(self, tmp_path):
        mgr1 = NeuralCutoverManager(state_dir=tmp_path)
        mgr1.state.shadow_iterations = 25
        mgr1.state.shadow_concordance = 0.65
        mgr1._save()

        mgr2 = NeuralCutoverManager(state_dir=tmp_path)
        assert mgr2.state.shadow_iterations == 25
        assert abs(mgr2.state.shadow_concordance - 0.65) < 1e-6

    def test_record_shadow_concordant(self, mgr):
        """Concordant score (within 0.15) should increase concordance."""
        for _ in range(10):
            mgr.record_shadow_comparison(0.7, 0.72)  # diff = 0.02 < 0.15
        assert mgr.state.shadow_concordance > 0.0
        assert mgr.state.shadow_iterations == 10

    def test_record_shadow_discordant(self, mgr):
        """Discordant score (>0.15 diff) should decrease concordance."""
        # First build up some concordance
        for _ in range(20):
            mgr.record_shadow_comparison(0.7, 0.72)
        initial = mgr.state.shadow_concordance

        # Now add discordant entries
        for _ in range(20):
            mgr.record_shadow_comparison(0.2, 0.9)  # diff = 0.7 >> 0.15
        assert mgr.state.shadow_concordance < initial

    def test_shadow_to_ab_transition(self, mgr):
        """After enough concordant iterations, should advance to AB_TEST."""
        for _ in range(60):
            mgr.record_shadow_comparison(0.6, 0.65)
        assert mgr.state.phase == CutoverPhase.AB_TEST

    def test_ab_to_primary_transition(self, mgr):
        """Force into AB, then record enough neural wins to advance."""
        mgr.state.phase = CutoverPhase.AB_TEST
        mgr._save()

        for _ in range(110):
            mgr.record_ab_result(neural_quality=0.8, heuristic_quality=0.5)
        assert mgr.state.phase == CutoverPhase.PRIMARY

    def test_ab_does_not_advance_on_heuristic_wins(self, mgr):
        """If heuristic keeps winning, stay in AB_TEST."""
        mgr.state.phase = CutoverPhase.AB_TEST
        mgr._save()

        for _ in range(110):
            mgr.record_ab_result(neural_quality=0.3, heuristic_quality=0.8)
        assert mgr.state.phase == CutoverPhase.AB_TEST

    def test_model_retrain_resets_to_shadow(self, mgr):
        """Retraining the model must reset to Shadow for re-validation."""
        mgr.state.phase = CutoverPhase.PRIMARY
        mgr.state.shadow_iterations = 100
        mgr.state.shadow_concordance = 0.9
        mgr._save()

        mgr.on_model_retrained("v2")
        assert mgr.state.phase == CutoverPhase.SHADOW
        assert mgr.state.shadow_iterations == 0
        assert mgr.state.shadow_concordance == 0.0
        assert mgr.state.model_version == "v2"

    def test_get_status(self, mgr):
        mgr.record_shadow_comparison(0.6, 0.7)
        status = mgr.get_status()
        assert status["phase"] == "shadow"
        assert status["shadow_iterations"] == 1
        assert "shadow_concordance" in status
        assert "ab_test_win_rate" in status

    def test_corrupted_state_file_recovers(self, tmp_path):
        """If state file is corrupted JSON, should fall back to default."""
        state_dir = tmp_path / "neural_scorer"
        state_dir.mkdir(parents=True)
        (state_dir / "cutover_state.json").write_text("NOT JSON")
        mgr = NeuralCutoverManager(state_dir=tmp_path)
        assert mgr.state.phase == CutoverPhase.SHADOW
