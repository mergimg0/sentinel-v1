"""Tests for the Thinking Block Compiler + Phase Classifier + Tactic Profiler."""

import sys
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest

from thinking_compiler import (
    SegmentType, SegmentClassifier, ChannelExtractor,
    ThinkingBlockCompiler, CompilationResult, get_compiler,
)
from phase_classifier import (
    CognitivePhase, PhaseClassifier, PhaseClassification,
    PHASE_MODULATIONS, get_phase_modulation,
)
from tactic_profiler import (
    TacticProfiler, TacticGap, _jaccard_word_similarity,
)


# --- S1: Thinking Block Compiler ---

class TestSegmentClassifier:
    def setup_method(self):
        self.classifier = SegmentClassifier()

    def test_uncertainty_classification(self):
        segments = self.classifier.classify_block("I'm not sure if this is the right approach.")
        assert len(segments) >= 1
        assert segments[0].segment_type == SegmentType.UNCERTAINTY
        assert segments[0].confidence >= 0.80

    def test_decision_classification(self):
        segments = self.classifier.classify_block(
            "I'll go with approach A because it handles edge cases better."
        )
        assert len(segments) >= 1
        assert segments[0].segment_type == SegmentType.DECISION
        assert segments[0].confidence >= 0.85

    def test_self_correction_classification(self):
        segments = self.classifier.classify_block("Wait, that's wrong. Let me reconsider this.")
        assert len(segments) >= 1
        assert segments[0].segment_type == SegmentType.SELF_CORRECTION
        assert segments[0].confidence >= 0.90

    def test_hypothesis_classification(self):
        segments = self.classifier.classify_block("Let me consider whether there is a circular import issue.")
        assert len(segments) >= 1
        assert segments[0].segment_type == SegmentType.HYPOTHESIS

    def test_evaluation_classification(self):
        segments = self.classifier.classify_block("Looking at the file, the evidence shows a pattern.")
        assert len(segments) >= 1
        assert segments[0].segment_type == SegmentType.EVALUATION

    def test_cross_reference_classification(self):
        segments = self.classifier.classify_block(
            "This is similar to the pattern we saw in the auth module."
        )
        assert len(segments) >= 1
        assert segments[0].segment_type == SegmentType.CROSS_REFERENCE

    def test_tactic_deployment_classification(self):
        segments = self.classifier.classify_block(
            "Let me apply the standard approach here and check if the result is valid."
        )
        assert len(segments) >= 1
        # Could be TACTIC_DEPLOYMENT or HYPOTHESIS depending on pattern priority
        assert segments[0].segment_type in (SegmentType.TACTIC_DEPLOYMENT, SegmentType.HYPOTHESIS)

    def test_opaque_classification(self):
        segments = self.classifier.classify_block("The sky is blue today.")
        assert len(segments) >= 1
        assert segments[0].segment_type == SegmentType.OPAQUE

    def test_empty_block(self):
        segments = self.classifier.classify_block("")
        assert segments == []

    def test_multi_segment_block(self):
        text = (
            "I think this could be a bug in the parser. "
            "Looking at the output, the data shows corrupted entries. "
            "I'll go with fixing the serialization logic."
        )
        segments = self.classifier.classify_block(text)
        assert len(segments) >= 1
        types = {s.segment_type for s in segments}
        assert len(types) >= 1  # At least some classification

    def test_entity_extraction(self):
        segments = self.classifier.classify_block(
            "I think the issue is in auth.py:42 where the `validate_token` function fails."
        )
        all_entities = []
        for seg in segments:
            all_entities.extend(seg.extracted_entities)
        assert any("auth.py" in e for e in all_entities)


class TestChannelExtractor:
    def setup_method(self):
        self.classifier = SegmentClassifier()
        self.extractor = ChannelExtractor()

    def test_uncertainty_extraction(self):
        text = (
            "I'm not sure about the approach here. "
            "The data could be stale or the cache might be corrupted. "
            "I'll go with clearing the cache since that's safest."
        )
        segments = self.classifier.classify_block(text)
        uncertainties = self.extractor.extract_uncertainties(segments)
        if uncertainties:
            assert uncertainties[0].claim != ""

    def test_contrastive_pair_extraction(self):
        text = (
            "I think we could use a hash map for O(1) lookup. "
            "Maybe a sorted array would work for range queries. "
            "Looking at the requirements, we need both lookup and range. "
            "I'll go with a balanced BST since it handles both cases."
        )
        segments = self.classifier.classify_block(text)
        pairs = self.extractor.extract_contrastive_pairs(segments)
        # May or may not extract pairs depending on segment classification
        # The test verifies no errors occur
        assert isinstance(pairs, list)

    def test_tactic_usage_extraction(self):
        text = "Let me verify that the invariant holds by checking the test output."
        segments = self.classifier.classify_block(text)
        usages = self.extractor.extract_tactic_usages(segments)
        assert isinstance(usages, list)


class TestCompiler:
    def test_compile_block(self, tmp_path):
        compiler = ThinkingBlockCompiler(tmp_path)
        result = compiler.compile_block(
            text="I think the bug is in auth.py. Looking at the logs, the error is clear. I'll fix the validation.",
            block_id="test1",
            session_id="s1",
        )
        assert result.block_id == "test1"
        assert result.block_length > 0
        assert len(result.segments) > 0
        assert 0.0 <= result.extraction_yield <= 1.0
        assert result.compilation_time_ms >= 0

    def test_compile_performance(self, tmp_path):
        compiler = ThinkingBlockCompiler(tmp_path)
        large_text = "I think this is a complex problem. " * 300  # ~10K chars
        t0 = time.monotonic()
        for _ in range(10):
            compiler.compile_block(text=large_text, block_id="perf")
        elapsed = (time.monotonic() - t0) * 1000 / 10
        assert elapsed < 200  # <200ms per block average (generous for CI)

    def test_persistence(self, tmp_path):
        compiler = ThinkingBlockCompiler(tmp_path)
        compiler.compile_block(text="Test block 1", block_id="b1")
        compiler.compile_block(text="Test block 2", block_id="b2")
        results = compiler.read_recent(10)
        assert len(results) == 2

    def test_stats(self, tmp_path):
        compiler = ThinkingBlockCompiler(tmp_path)
        compiler.compile_block(text="I think this might work.", block_id="b1")
        stats = compiler.stats()
        assert stats["blocks_compiled"] == 1

    def test_extraction_yield_differs(self, tmp_path):
        compiler = ThinkingBlockCompiler(tmp_path)
        # High classifiability
        r1 = compiler.compile_block(
            text="I think X. I'm not sure about Y. I'll go with Z. Wait, actually W.",
            block_id="high",
        )
        # Low classifiability
        r2 = compiler.compile_block(
            text="The quick brown fox jumps over the lazy dog repeatedly.",
            block_id="low",
        )
        # r1 should have higher yield than r2
        assert r1.extraction_yield >= r2.extraction_yield or r2.extraction_yield == 0.0

    def test_module_api(self, tmp_path):
        compiler = get_compiler(tmp_path)
        assert compiler is not None
        result = compiler.compile_block(text="Test", block_id="api")
        assert result.block_id == "api"


# --- S4: Phase Classifier ---

class TestPhaseClassifier:
    def _make_compilation(self, segment_types: list[str]):
        """Create a mock compilation with given segment types."""
        from thinking_compiler import ThinkingSegment
        segments = [
            ThinkingSegment(segment_type=SegmentType(st), text="test", confidence=0.8)
            for st in segment_types
        ]
        return CompilationResult(segments=segments, cross_references=[])

    def test_confusion_phase(self):
        classifier = PhaseClassifier()
        # 40% uncertainty + 20% self_correction + rest mixed
        types = (["uncertainty"] * 4 + ["self_correction"] * 2 +
                 ["hypothesis"] * 1 + ["evaluation"] * 1 +
                 ["decision"] * 1 + ["cross_reference"] * 1)
        compilation = self._make_compilation(types)
        result = classifier.classify(compilation)
        assert result.phase == CognitivePhase.CONFUSION
        assert result.entropy > 0.5

    def test_recognition_phase(self):
        classifier = PhaseClassifier()
        types = ["evaluation"] * 4 + ["decision"] * 3 + ["hypothesis"] * 3
        compilation = self._make_compilation(types)
        result = classifier.classify(compilation)
        assert result.phase in (CognitivePhase.RECOGNITION, CognitivePhase.SYNTHESIS)

    def test_phase_transition_detected(self):
        classifier = PhaseClassifier()
        # First block: confusion
        types1 = ["uncertainty"] * 5 + ["self_correction"] * 3 + ["hypothesis"] * 2
        r1 = classifier.classify(self._make_compilation(types1))

        # Second block: recognition (different distribution)
        types2 = ["evaluation"] * 5 + ["decision"] * 4 + ["hypothesis"] * 1
        r2 = classifier.classify(self._make_compilation(types2))

        if r1.phase != r2.phase:
            assert r2.transition_from is not None

    def test_phase_modulation_values(self):
        # SYNTHESIS should boost idea_reactor to 1.4
        mod = get_phase_modulation(CognitivePhase.SYNTHESIS, "idea_reactor")
        assert mod == 1.4

        # CONFUSION should dampen idea_reactor to 0.7
        mod = get_phase_modulation(CognitivePhase.CONFUSION, "idea_reactor")
        assert mod == 0.7

        # SATURATION should boost orange_team to 1.4
        mod = get_phase_modulation(CognitivePhase.SATURATION, "orange_team")
        assert mod == 1.4

    def test_all_phases_have_all_modes(self):
        for phase in CognitivePhase:
            mods = PHASE_MODULATIONS[phase]
            for mode in ["arch_sentinel", "token_economist", "orange_team",
                         "idea_reactor", "insight_miner", "prompt_forge"]:
                assert mode in mods, f"Missing {mode} in {phase}"

    def test_modulation_bounds(self):
        for phase in CognitivePhase:
            for mode, factor in PHASE_MODULATIONS[phase].items():
                assert 0.6 <= factor <= 1.4, f"{phase}.{mode} = {factor} out of bounds"


# --- S2: Tactic Profiler ---

class TestJaccardSimilarity:
    def test_identical(self):
        assert _jaccard_word_similarity("check the deposit", "check the deposit") == 1.0

    def test_similar(self):
        sim = _jaccard_word_similarity(
            "Check deposit protected within timeframe",
            "Verify deposit protection within the period",
        )
        assert sim >= 0.2  # Shared words: deposit, within

    def test_different(self):
        sim = _jaccard_word_similarity("quantum mechanics equation", "banana chocolate recipe")
        assert sim < 0.1

    def test_empty(self):
        assert _jaccard_word_similarity("", "") == 0.0


class TestTacticProfiler:
    def test_register_new_tactic(self, tmp_path):
        profiler = TacticProfiler(tmp_path)
        tid = profiler.register_deployment("Check statutory timeframe for deposit", "legal")
        assert tid != ""
        profile = profiler.get_profile("legal")
        assert profile.total_deployments == 1

    def test_match_existing_tactic(self, tmp_path):
        profiler = TacticProfiler(tmp_path)
        tid1 = profiler.register_deployment("Check statutory timeframe for deposit protection", "legal")
        tid2 = profiler.register_deployment("Verify deposit was protected within statutory period", "legal")
        # These share enough words to match (Jaccard >= 0.3)
        # tid1 == tid2 if matched, otherwise different
        profile = profiler.get_profile("legal")
        assert profile.total_deployments == 2

    def test_proficiency_convergence(self, tmp_path):
        profiler = TacticProfiler(tmp_path)
        tid = profiler.register_deployment("Test pattern", "code")
        # 15 successes, 5 failures
        for _ in range(15):
            profiler.update_proficiency(tid, True)
        for _ in range(5):
            profiler.update_proficiency(tid, False)

        tactic = profiler.get_tactic(tid)
        assert tactic is not None
        # After 20 updates with 75% success, proficiency should be approaching 0.75
        assert 0.5 < tactic.proficiency_score < 0.95

    def test_gap_detection_low_proficiency(self, tmp_path):
        profiler = TacticProfiler(tmp_path)
        tid = profiler.register_deployment("Difficult pattern", "code")
        # Register 5 more deployments to meet threshold
        for _ in range(5):
            profiler.register_deployment("Difficult pattern", "code")
        # Make it low proficiency
        for _ in range(10):
            profiler.update_proficiency(tid, False)

        gaps = profiler.detect_gaps("code")
        low_prof_gaps = [g for g in gaps if g.gap_type == "low_proficiency"]
        assert len(low_prof_gaps) >= 1

    def test_persistence(self, tmp_path):
        profiler1 = TacticProfiler(tmp_path)
        tid = profiler1.register_deployment("Persisted pattern", "math")

        profiler2 = TacticProfiler(tmp_path)
        tactic = profiler2.get_tactic(tid)
        assert tactic is not None
        assert tactic.pattern_description == "Persisted pattern"

    def test_multi_domain(self, tmp_path):
        profiler = TacticProfiler(tmp_path)
        profiler.register_deployment("Pattern A", "legal")
        profiler.register_deployment("Pattern B", "code")
        profiler.register_deployment("Pattern C", "math")
        domains = profiler.get_all_domains()
        assert len(domains) == 3
