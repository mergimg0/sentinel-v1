"""Tests for GRPO engine with SOS axiom verification."""

import random

import pytest

pytestmark = pytest.mark.slow

from grpo import SentinelGRPO, normalize_weights, generate_perturbations
from meta_grpo import _cosine_similarity, _file_overlap, _meta_weight_contention, MetaGRPO
from models import Interaction
from state import StateManager
import config


@pytest.fixture
def tmp_grpo(tmp_path):
    state = StateManager(state_dir=tmp_path)
    return SentinelGRPO(state_manager=state)


class TestNormalizeWeights:
    def test_normalize_sums_to_one(self):
        w = {"a": 0.3, "b": 0.5, "c": 0.7}
        n = normalize_weights(w)
        assert abs(sum(n.values()) - 1.0) < 1e-9

    def test_normalize_preserves_ratios(self):
        w = {"a": 2.0, "b": 4.0}
        n = normalize_weights(w)
        assert abs(n["b"] / n["a"] - 2.0) < 1e-9


class TestGeneratePerturbations:
    def test_generates_correct_count(self):
        w = {"a": 0.5, "b": 0.5}
        perts = generate_perturbations(w, n=10, sigma=0.05)
        assert len(perts) == 10

    def test_perturbations_are_normalized(self):
        w = config.MODE_DEFAULTS["prompt_forge"]
        perts = generate_perturbations(w, n=10, sigma=0.05)
        for p in perts:
            assert abs(sum(p.values()) - 1.0) < 1e-9

    def test_perturbations_have_positive_values(self):
        w = config.MODE_DEFAULTS["prompt_forge"]
        random.seed(42)
        perts = generate_perturbations(w, n=100, sigma=0.05)
        for p in perts:
            for v in p.values():
                assert v > 0

    def test_perturbations_differ_from_original(self):
        w = {"a": 0.5, "b": 0.5}
        perts = generate_perturbations(w, n=10, sigma=0.05)
        any_different = any(abs(p["a"] - w["a"]) > 1e-6 for p in perts)
        assert any_different


class TestSOSAxioms:
    """Verify the three SOS axioms hold for GRPO updates."""

    def test_monotone_improvement_rejects_worse(self, tmp_grpo):
        """If no perturbation improves, weights stay unchanged."""
        interactions = [
            Interaction(turn=1, user_prompt="x", task_completed=True),
            Interaction(turn=2, user_prompt="y", task_completed=True),
            Interaction(turn=3, user_prompt="z", task_completed=True),
        ]
        initial = config.MODE_DEFAULTS["prompt_forge"].copy()
        result = tmp_grpo.tune("prompt_forge", interactions)
        initial_score = tmp_grpo._evaluate("prompt_forge", initial, interactions)
        result_score = tmp_grpo._evaluate("prompt_forge", result, interactions)
        assert result_score >= initial_score - 1e-9

    def test_bounded_step(self, tmp_grpo):
        """Update distance is bounded by blend ratio."""
        interactions = [
            Interaction(turn=1, user_prompt="x", task_completed=False, user_correction=True),
            Interaction(turn=2, user_prompt="y", task_completed=True),
            Interaction(turn=3, user_prompt="z", task_completed=False),
        ]
        initial = config.MODE_DEFAULTS["prompt_forge"].copy()
        random.seed(42)
        result = tmp_grpo.tune("prompt_forge", interactions)
        dist = sum((initial[k] - result[k]) ** 2 for k in initial) ** 0.5
        max_step = config.GRPO_BLEND_RATIO * 2
        assert dist <= max_step

    def test_constraint_preservation(self, tmp_grpo):
        """All weights remain positive and sum to 1 after update."""
        interactions = [
            Interaction(turn=1, user_prompt="x", task_completed=False, user_correction=True),
            Interaction(turn=2, user_prompt="y", task_completed=True),
            Interaction(turn=3, user_prompt="z", task_completed=False),
        ]
        random.seed(42)
        result = tmp_grpo.tune("prompt_forge", interactions)
        assert abs(sum(result.values()) - 1.0) < 1e-9
        for v in result.values():
            assert v > 0


class TestGRPOTune:
    def test_tune_returns_dict(self, tmp_grpo):
        interactions = [
            Interaction(turn=1, user_prompt="test", task_completed=True),
        ]
        result = tmp_grpo.tune("prompt_forge", interactions)
        assert isinstance(result, dict)
        assert set(result.keys()) == set(config.MODE_DEFAULTS["prompt_forge"].keys())

    def test_tune_persists_sos_state(self, tmp_grpo):
        interactions = [
            Interaction(turn=1, user_prompt="x", task_completed=False, user_correction=True),
            Interaction(turn=2, user_prompt="y", task_completed=True),
            Interaction(turn=3, user_prompt="z", task_completed=True),
        ]
        random.seed(42)
        tmp_grpo.tune("prompt_forge", interactions)
        loaded = tmp_grpo.state_manager.load_sos("prompt_forge")
        assert loaded.iteration >= 1
        assert len(loaded.orbit) >= 1

    def test_orbit_is_monotone_over_multiple_tunes(self, tmp_grpo):
        """The orbit sequence a(n) must be monotone non-decreasing."""
        random.seed(42)
        for i in range(5):
            interactions = [
                Interaction(turn=j, user_prompt=f"p{j}",
                            task_completed=(j % 2 == 0),
                            user_correction=(j % 3 == 0))
                for j in range(1, 4)
            ]
            tmp_grpo.tune("prompt_forge", interactions)

        sos = tmp_grpo.state_manager.load_sos("prompt_forge")
        orbit = sos.orbit
        for i in range(1, len(orbit)):
            assert orbit[i] >= orbit[i - 1] - 1e-9, (
                f"Orbit not monotone: a({i-1})={orbit[i-1]}, a({i})={orbit[i]}"
            )


class TestCosineSimilarity:
    """Tests for _cosine_similarity interference detection."""

    def test_identical_vectors(self):
        v = {"a": 0.5, "b": 0.3, "c": 0.2}
        assert abs(_cosine_similarity(v, v) - 1.0) < 1e-9

    def test_disjoint_keys_returns_one(self):
        """Orthogonal modes (no common weight keys) cannot interfere."""
        pf = {"specificity": 0.2, "constraints": 0.15, "context": 0.2}
        ot = {"security": 0.2, "edge_cases": 0.2, "scalability": 0.15}
        assert _cosine_similarity(pf, ot) == 1.0

    def test_empty_vector_returns_zero(self):
        assert _cosine_similarity({}, {"a": 1.0}) == 0.0
        assert _cosine_similarity({"a": 1.0}, {}) == 0.0
        assert _cosine_similarity({}, {}) == 0.0

    def test_partial_overlap(self):
        v1 = {"a": 0.5, "b": 0.3, "c": 0.2}
        v2 = {"a": 0.5, "b": 0.3, "d": 0.2}
        sim = _cosine_similarity(v1, v2)
        assert 0.0 < sim < 1.0  # partial overlap = intermediate similarity

    def test_opposing_weights_low_similarity(self):
        """Same keys but inverted priorities should show low similarity."""
        v1 = {"a": 0.9, "b": 0.1}
        v2 = {"a": 0.1, "b": 0.9}
        sim = _cosine_similarity(v1, v2)
        assert sim < 0.5  # genuinely contradictory


class TestInterferenceDetection:
    """Tests for the interference detector with contention + file overlap."""

    def test_cosine_not_used_for_cross_mode(self):
        """cosine similarity is only valid when modes share weight keys.
        Cross-mode interference uses meta-weight contention + file overlap instead."""
        pf = {"specificity": 0.7, "constraints": 0.06}
        ot = {"security": 0.74, "edge_cases": 0.05}
        # Disjoint keys → cosine is meaningless, returns 1.0
        assert _cosine_similarity(pf, ot) == 1.0

    def test_no_interference_without_file_overlap(self, tmp_path):
        """Disjoint modes discussing different files = no interference."""
        state = StateManager(state_dir=tmp_path)
        meta = MetaGRPO(state_manager=state)

        injections = [
            {"turn": 1, "mode": "prompt_forge", "injectable_text": "Fix config.py:24"},
            {"turn": 1, "mode": "orange_team", "injectable_text": "Check daemon.py:183"},
        ]
        interferences = meta.detect_interference(injections)
        assert len(interferences) == 0

    def test_no_interference_for_cooperative_overlap(self, tmp_path):
        """Same file but no action conflict = cooperative, not interfering."""
        state = StateManager(state_dir=tmp_path)
        meta = MetaGRPO(state_manager=state)

        injections = [
            {"turn": 1, "mode": "prompt_forge", "injectable_text": "Fix daemon_hooks.py:322 threshold"},
            {"turn": 1, "mode": "orange_team", "injectable_text": "daemon_hooks.py:322 has injection bypass"},
        ]
        interferences = meta.detect_interference(injections)
        # File overlap + no action conflict = cooperative, score = 0.0
        assert len(interferences) == 0

    def test_interference_with_action_conflict(self, tmp_path):
        """Same file + opposing actions = genuine interference."""
        state = StateManager(state_dir=tmp_path)
        meta = MetaGRPO(state_manager=state)

        injections = [
            {"turn": 1, "mode": "prompt_forge", "injectable_text": "Add error handling to daemon_hooks.py inject endpoint"},
            {"turn": 1, "mode": "orange_team", "injectable_text": "Remove error handling from daemon_hooks.py inject endpoint"},
        ]
        interferences = meta.detect_interference(injections)
        assert len(interferences) == 1
        assert interferences[0]["pairs"][0]["action_conflict"] > 0.3

    def test_event_log_format_unpacking(self, tmp_path):
        """detect_interference unpacks 'selected' list from event-log format."""
        state = StateManager(state_dir=tmp_path)
        meta = MetaGRPO(state_manager=state)

        # Use conflicting actions to ensure unpacking + detection both work
        events = [{
            "turn": 1,
            "type": "injection_delivered",
            "selected": [
                {"mode": "prompt_forge", "text": "Add validation to daemon_api.py inject"},
                {"mode": "orange_team", "text": "Remove validation from daemon_api.py inject"},
            ],
        }]
        interferences = meta.detect_interference(events)
        assert len(interferences) > 0
        assert "prompt_forge" in interferences[0]["modes"]
        assert "orange_team" in interferences[0]["modes"]

    def test_file_overlap_function(self):
        """_file_overlap detects shared file paths in text."""
        assert _file_overlap("Fix daemon_hooks.py:322", "daemon_hooks.py has a bug") is True
        assert _file_overlap("Fix config.py:24", "daemon.py is broken") is False
        assert _file_overlap("no paths here", "also no paths") is False

    def test_single_mode_no_interference(self, tmp_path):
        """Single mode on a turn = no interference possible."""
        state = StateManager(state_dir=tmp_path)
        meta = MetaGRPO(state_manager=state)

        injections = [
            {"turn": 1, "mode": "prompt_forge", "injectable_text": "suggestion"},
        ]
        interferences = meta.detect_interference(injections)
        assert len(interferences) == 0


class TestWeightAwareEvaluation:
    """Bug 1: _evaluate must differentiate weight vectors."""

    def test_evaluate_differentiates_weight_vectors(self, tmp_grpo):
        """Two weight vectors emphasizing different categories must produce different scores."""
        interactions = [
            Interaction(
                turn=1, user_prompt="test",
                task_completed=True,
                insights_adopted=[{"mode": "insight_miner", "category": "decisions", "text": "decision"}],
            ),
        ]

        weights_a = {"decisions": 0.4, "patterns": 0.2, "solutions": 0.15,
                     "failures": 0.1, "extraction_threshold": 0.1, "novelty_bias": 0.05}
        weights_b = {"decisions": 0.05, "patterns": 0.2, "solutions": 0.15,
                     "failures": 0.4, "extraction_threshold": 0.1, "novelty_bias": 0.1}

        score_a = tmp_grpo._evaluate("insight_miner", weights_a, interactions)
        score_b = tmp_grpo._evaluate("insight_miner", weights_b, interactions)
        assert abs(score_a - score_b) > 0.02, f"Scores too close: {score_a} vs {score_b}"

    def test_heuristic_score_accepts_weights(self, tmp_grpo):
        """_heuristic_score should accept optional weights parameter."""
        interactions = [
            Interaction(turn=1, user_prompt="test", task_completed=True),
        ]
        # Without weights (backward compatible)
        score_no_weights = tmp_grpo._heuristic_score(interactions, "prompt_forge")
        # With weights
        weights = config.MODE_DEFAULTS["prompt_forge"]
        score_with_weights = tmp_grpo._heuristic_score(interactions, "prompt_forge", weights)
        # Both should return valid scores
        assert 0.0 <= score_no_weights <= 1.0
        assert 0.0 <= score_with_weights <= 1.0


class TestNoDormancyPenalty:
    """Bug 2: IM evaluator score should not depend on orbit flatness."""

    def test_no_dormancy_penalty_in_evaluator(self, tmp_grpo):
        """IM evaluator score should not depend on orbit flatness."""
        interactions = [
            Interaction(turn=1, user_prompt="test", task_completed=True),
        ]

        # Simulate flatlined orbit
        sos = tmp_grpo.state_manager.load_sos("insight_miner")
        sos.orbit = [0.30] * 10  # perfectly flat, std=0
        tmp_grpo.state_manager.save_sos(sos)

        score = tmp_grpo._heuristic_score(interactions, "insight_miner")
        # Score should NOT be multiplied by 0.7 — dormancy penalty removed
        assert score > 0.3, f"Score {score} appears to have dormancy penalty applied"

    def test_flat_orbit_no_score_reduction(self, tmp_grpo):
        """Flat vs varied orbit should not affect _heuristic_score for IM."""
        interactions = [
            Interaction(turn=1, user_prompt="t1", task_completed=True),
            Interaction(turn=2, user_prompt="t2", task_completed=True),
        ]

        # Flat orbit
        sos_flat = tmp_grpo.state_manager.load_sos("insight_miner")
        sos_flat.orbit = [0.30] * 10
        tmp_grpo.state_manager.save_sos(sos_flat)
        score_flat = tmp_grpo._heuristic_score(interactions, "insight_miner")

        # Varied orbit
        sos_varied = tmp_grpo.state_manager.load_sos("insight_miner")
        sos_varied.orbit = [0.20, 0.25, 0.30, 0.35, 0.40, 0.35, 0.30, 0.25, 0.20, 0.30]
        tmp_grpo.state_manager.save_sos(sos_varied)
        score_varied = tmp_grpo._heuristic_score(interactions, "insight_miner")

        # Scores should be equal — orbit state should not affect heuristic scoring
        assert abs(score_flat - score_varied) < 1e-9, (
            f"Orbit shape affected score: flat={score_flat}, varied={score_varied}"
        )
