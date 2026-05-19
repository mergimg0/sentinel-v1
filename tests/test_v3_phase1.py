"""Tests for V3 Phase 1: S8 compaction bridge, S9 GRPO signal, S10 symbol index, S5 injection format."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
from compaction_bridge import CompactionBridge, extract_key_facts, on_post_tool_compaction_check, on_pre_tool_compaction_reinject
from thinking_tripwire import thinking_efficiency_signal, escalate_critical
from injection_format import InjectionV2, ActionableSuggestion, generate_suggestions, _matches_anti_pattern


# --- S8: Compaction Bridge ---

class TestCompactionBridge:
    def test_no_compaction_on_increase(self):
        bridge = CompactionBridge()
        assert not bridge.check_compaction("s1", 50)
        assert not bridge.check_compaction("s1", 52)
        assert not bridge.check_compaction("s1", 54)

    def test_compaction_detected_on_decrease(self):
        bridge = CompactionBridge()
        bridge.check_compaction("s1", 50)
        bridge.check_compaction("s1", 52)
        bridge.check_compaction("s1", 54)
        assert bridge.check_compaction("s1", 30)  # Compacted!

    def test_pending_reinject_flag(self):
        bridge = CompactionBridge()
        bridge.check_compaction("s1", 50)
        bridge.check_compaction("s1", 30)  # Compaction
        assert bridge.has_pending_reinject("s1")
        bridge.clear_pending("s1")
        assert not bridge.has_pending_reinject("s1")

    def test_generate_reinject_context_with_data(self):
        bridge = CompactionBridge()
        cache_data = {
            "reads": {
                "/src/config.py": {"turn": 5, "summary": "DB_URL = test\nMAX_RETRIES = 3"},
                "/src/main.py": {"turn": 3, "summary": "def main(): pass"},
            }
        }
        context = bridge.generate_reinject_context(cache_data, max_facts=5)
        assert context is not None
        assert "compacted" in context.lower()
        assert len(context) <= 600

    def test_generate_reinject_empty_cache(self):
        bridge = CompactionBridge()
        assert bridge.generate_reinject_context({"reads": {}}) is None

    def test_extract_key_facts_with_code(self):
        content = "def process_data():\n    pass\n\nclass MyModel:\n    pass\n\nimport json"
        facts = extract_key_facts("/test.py", content)
        assert any("process_data" in f for f in facts)
        assert any("MyModel" in f for f in facts)

    def test_extract_key_facts_empty(self):
        facts = extract_key_facts("/test.py", "")
        assert facts == []


# --- S9: GRPO Signal ---

class TestThinkingEfficiency:
    def test_short_block_high_efficiency(self):
        assert thinking_efficiency_signal(500) == pytest.approx(0.95)

    def test_10k_block_zero_efficiency(self):
        assert thinking_efficiency_signal(10000) == 0.0

    def test_20k_block_capped(self):
        assert thinking_efficiency_signal(20000) == 0.0

    def test_zero_block(self):
        assert thinking_efficiency_signal(0) == 1.0

    def test_5k_block_half_efficiency(self):
        assert thinking_efficiency_signal(5000) == pytest.approx(0.5)

    def test_escalate_critical(self, tmp_path):
        results = escalate_critical(tmp_path, block_length=15000, turn=10, session_id="s1")
        assert len(results) == 2
        assert any("coach" in r for r in results)
        assert any("idea_reactor" in r for r in results)
        # Verify files were written
        assert (tmp_path / "tripwire_escalations" / "coach_pending.jsonl").exists()
        assert (tmp_path / "tripwire_escalations" / "idea_reactor_pending.jsonl").exists()


# --- S5: Injection Format v2 ---

class TestInjectionFormat:
    def test_format_basic(self):
        inj = InjectionV2(
            finding="Circular import detected in auth.py",
            suggestions=[
                ActionableSuggestion(text="Read auth.py:42", suggestion_type="file_reference", priority=2),
            ],
            source_modes=["arch_sentinel"],
            confidence=0.85,
            q_value=0.6,
        )
        formatted = inj.format()
        assert "[SENTINEL]" in formatted
        assert "Circular import" in formatted
        assert "-> Read auth.py:42" in formatted
        assert "arch_sentinel" in formatted
        assert "0.85" in formatted

    def test_format_max_3_suggestions(self):
        inj = InjectionV2(
            finding="Test",
            suggestions=[
                ActionableSuggestion(text=f"Suggestion {i}", suggestion_type="conceptual", priority=i)
                for i in range(5)
            ],
        )
        lines = inj.format().split("\n")
        suggestion_lines = [l for l in lines if l.strip().startswith("->")]
        assert len(suggestion_lines) <= 3

    def test_from_raw(self):
        inj = InjectionV2.from_raw(
            "[SENTINEL:AS] Module has circular import at auth.py:42. Check imports.",
            mode="arch_sentinel",
            confidence=0.9,
        )
        assert inj.source_modes == ["arch_sentinel"]
        assert "SENTINEL" not in inj.finding  # Prefix stripped
        assert inj.confidence == 0.9

    def test_anti_pattern_rejection(self):
        assert _matches_anti_pattern("Consider refactoring the code")
        assert _matches_anti_pattern("Review the code carefully")
        assert not _matches_anti_pattern("Read auth.py:42")

    def test_generate_suggestions_file_ref(self):
        text = "The circular import is at auth.py:42 and also affects models.py:10"
        suggestions = generate_suggestions(text)
        file_refs = [s for s in suggestions if s.suggestion_type == "file_reference"]
        assert len(file_refs) >= 1

    def test_generate_suggestions_dedup(self):
        text = "Run tests for auth.py:42"
        suggestions = generate_suggestions(text, recent_tool_calls=["Read auth.py:42"])
        # Should not suggest reading auth.py:42 since it was recently done
        for s in suggestions:
            assert s.text != "Read auth.py:42"

    def test_empty_format(self):
        inj = InjectionV2(finding="No issues found", source_modes=["test"])
        formatted = inj.format()
        assert "[SENTINEL]" in formatted
