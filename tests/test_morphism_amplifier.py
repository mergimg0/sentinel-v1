"""Tests for Morphism Detector + Real-Time Amplifier."""

import sys
from pathlib import Path
from datetime import datetime, timezone, timedelta
sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest

from morphism_detector import (
    MorphismDetector, Morphism, compute_structural_similarity,
    _segment_pattern_signature,
)
from realtime_amplifier import (
    RewardSignalType, RealtimeReward, REWARD_STRENGTHS,
    ImplicitRewardDetector, RealtimeGRPOBridge,
    ConversationalCompiler,
)


# --- S3: Morphism Detector ---

class TestStructuralSimilarity:
    def test_identical_patterns(self):
        blocks_a = [{"segments": [
            {"segment_type": "hypothesis"}, {"segment_type": "evaluation"}, {"segment_type": "decision"}
        ]}]
        blocks_b = [{"segments": [
            {"segment_type": "hypothesis"}, {"segment_type": "evaluation"}, {"segment_type": "decision"}
        ]}]
        sim = compute_structural_similarity(blocks_a, blocks_b)
        assert sim >= 0.6

    def test_different_patterns(self):
        blocks_a = [{"segments": [
            {"segment_type": "hypothesis"}, {"segment_type": "decision"}
        ]}]
        blocks_b = [{"segments": [
            {"segment_type": "evaluation"}, {"segment_type": "uncertainty"}, {"segment_type": "evaluation"}
        ]}]
        sim = compute_structural_similarity(blocks_a, blocks_b)
        assert sim < 0.6

    def test_empty_blocks(self):
        assert compute_structural_similarity([], []) == 0.0

    def test_segment_pattern_signature(self):
        blocks = [
            {"segments": [{"segment_type": "hypothesis"}, {"segment_type": "decision"}]},
            {"segments": [{"segment_type": "hypothesis"}, {"segment_type": "decision"}]},
        ]
        sig = _segment_pattern_signature(blocks)
        assert sig == ["hypothesis", "decision"]


class TestMorphismDetector:
    def test_detect_candidates(self, tmp_path):
        detector = MorphismDetector(tmp_path)
        tactics = {
            "legal": {
                "t1": {
                    "exemplar_blocks": [{"segments": [
                        {"segment_type": "hypothesis"}, {"segment_type": "evaluation"},
                        {"segment_type": "decision"},
                    ]}],
                }
            },
            "code": {
                "t2": {
                    "exemplar_blocks": [{"segments": [
                        {"segment_type": "hypothesis"}, {"segment_type": "evaluation"},
                        {"segment_type": "decision"},
                    ]}],
                }
            },
        }
        candidates = detector.detect_candidates(tactics)
        assert len(candidates) >= 1
        assert candidates[0].structural_similarity >= 0.6

    def test_validate_morphism(self, tmp_path):
        detector = MorphismDetector(tmp_path)
        # Create a morphism manually
        m = Morphism(
            morphism_id="m1",
            source_tactic_id="t1", target_tactic_id="t2",
            source_domain="legal", target_domain="code",
            structural_similarity=0.7,
        )
        detector._graph.morphisms["m1"] = m
        detector._save()

        # Validate with 4/5 passing
        validated = detector.validate_morphism("m1", [True, True, True, True, False])
        assert validated
        assert detector._graph.morphisms["m1"].validated
        assert detector._graph.morphisms["m1"].empirical_transfer_score == pytest.approx(0.8)

    def test_validate_morphism_fails(self, tmp_path):
        detector = MorphismDetector(tmp_path)
        m = Morphism(morphism_id="m2", structural_similarity=0.7)
        detector._graph.morphisms["m2"] = m
        detector._save()

        validated = detector.validate_morphism("m2", [True, False, False, False, False])
        assert not validated

    def test_convergence_inheritance(self, tmp_path):
        detector = MorphismDetector(tmp_path)
        m = Morphism(morphism_id="m3", validated=True, structural_similarity=0.8)
        detector._graph.morphisms["m3"] = m
        detector._save()

        inherited = detector.check_convergence_inheritance("m3", source_proficiency=0.85)
        assert inherited
        assert detector._graph.morphisms["m3"].sos_convergence_inherited

    def test_no_inheritance_low_proficiency(self, tmp_path):
        detector = MorphismDetector(tmp_path)
        m = Morphism(morphism_id="m4", validated=True)
        detector._graph.morphisms["m4"] = m
        detector._save()

        inherited = detector.check_convergence_inheritance("m4", source_proficiency=0.5)
        assert not inherited

    def test_persistence(self, tmp_path):
        d1 = MorphismDetector(tmp_path)
        m = Morphism(morphism_id="m5", source_domain="legal", target_domain="code")
        d1._graph.morphisms["m5"] = m
        d1._save()

        d2 = MorphismDetector(tmp_path)
        assert "m5" in d2._graph.morphisms

    def test_stats(self, tmp_path):
        detector = MorphismDetector(tmp_path)
        stats = detector.stats()
        assert "total_morphisms" in stats
        assert "validated" in stats


# --- S5: Real-Time Amplifier ---

class TestImplicitRewardDetector:
    def test_implicit_adopt(self):
        detector = ImplicitRewardDetector()
        detector.register_injection("inj1", "The authentication module needs token validation refactoring")
        rewards = detector.check_utterance(
            "I agree the authentication token validation needs work, let me refactor that"
        )
        adopt_rewards = [r for r in rewards if r.signal_type == RewardSignalType.IMPLICIT_ADOPT]
        assert len(adopt_rewards) >= 1
        assert adopt_rewards[0].strength == 0.7

    def test_implicit_dismiss_timeout(self):
        detector = ImplicitRewardDetector(dismiss_timeout_seconds=60)
        detector.register_injection("inj2", "Some important finding about architecture")
        # Manually set surfaced_at to 65 seconds ago
        detector._pending[0]["surfaced_at"] = datetime.now(timezone.utc) - timedelta(seconds=65)
        rewards = detector.check_utterance("Completely unrelated topic here")
        dismiss_rewards = [r for r in rewards if r.signal_type == RewardSignalType.IMPLICIT_DISMISS]
        assert len(dismiss_rewards) >= 1
        assert dismiss_rewards[0].strength == -0.3

    def test_no_reward_within_window(self):
        detector = ImplicitRewardDetector(dismiss_timeout_seconds=60)
        detector.register_injection("inj3", "Some finding")
        # Check immediately with unrelated text — should not trigger either reward
        rewards = detector.check_utterance("Something else entirely")
        assert len(rewards) == 0

    def test_pending_count(self):
        detector = ImplicitRewardDetector()
        detector.register_injection("a", "Finding A about testing")
        detector.register_injection("b", "Finding B about deployment")
        assert detector.pending_count == 2


class TestRealtimeGRPOBridge:
    def test_buffer_and_trigger(self):
        bridge = RealtimeGRPOBridge(buffer_size=3)
        r1 = bridge.ingest_reward(RealtimeReward(
            signal_type=RewardSignalType.IMPLICIT_ADOPT, strength=0.7,
        ))
        assert r1 is None  # Not enough rewards yet

        r2 = bridge.ingest_reward(RealtimeReward(
            signal_type=RewardSignalType.IMPLICIT_ADOPT, strength=0.7,
        ))
        assert r2 is None

        r3 = bridge.ingest_reward(RealtimeReward(
            signal_type=RewardSignalType.IMPLICIT_DISMISS, strength=-0.3,
        ))
        assert r3 is not None  # Triggered!
        assert "response_quality" in r3
        assert 0.0 <= r3["response_quality"] <= 1.0

    def test_buffer_cleared_after_tune(self):
        bridge = RealtimeGRPOBridge(buffer_size=2)
        bridge.ingest_reward(RealtimeReward(strength=0.5))
        bridge.ingest_reward(RealtimeReward(strength=0.5))
        assert bridge.buffered_count == 0  # Cleared after tune

    def test_status(self):
        bridge = RealtimeGRPOBridge()
        status = bridge.status()
        assert "rewards_buffered" in status
        assert "last_tune_at" in status


class TestRewardStrengths:
    def test_adopt_positive(self):
        assert REWARD_STRENGTHS[RewardSignalType.IMPLICIT_ADOPT] > 0
        assert REWARD_STRENGTHS[RewardSignalType.EXPLICIT_ADOPT] > 0

    def test_dismiss_negative(self):
        assert REWARD_STRENGTHS[RewardSignalType.IMPLICIT_DISMISS] < 0
        assert REWARD_STRENGTHS[RewardSignalType.EXPLICIT_DISMISS] < 0

    def test_implicit_weaker_than_explicit(self):
        assert abs(REWARD_STRENGTHS[RewardSignalType.IMPLICIT_ADOPT]) < abs(REWARD_STRENGTHS[RewardSignalType.EXPLICIT_ADOPT])
        assert abs(REWARD_STRENGTHS[RewardSignalType.IMPLICIT_DISMISS]) < abs(REWARD_STRENGTHS[RewardSignalType.EXPLICIT_DISMISS])
