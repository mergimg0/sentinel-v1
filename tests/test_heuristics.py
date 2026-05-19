"""Tests for fast-path auto-injection heuristics."""

import pytest
from heuristics import analyze_prompt, analyze_stuck_pattern, analyze_token_waste, AutoInjectResult, classify_complexity, modulate_confidence
from models import Interaction
import config


class TestAnalyzePrompt:
    def test_short_prompt_suggests_files(self):
        result = analyze_prompt(
            prompt="fix bug",
            recent_files=["auth.py", "server.py"],
            strategy_weights=config.MODE_DEFAULTS["prompt_forge"],
        )
        assert result.should_inject is True
        assert "auth.py" in result.injectable_text
        assert result.category == "specificity"

    def test_long_specific_prompt_no_injection(self):
        result = analyze_prompt(
            prompt="Refactor the auth middleware in forgestream/auth.py to use async/await, keeping the same function signatures",
            recent_files=["auth.py"],
            strategy_weights=config.MODE_DEFAULTS["prompt_forge"],
        )
        assert result.should_inject is False

    def test_prompt_with_files_no_file_suggestion(self):
        result = analyze_prompt(
            prompt="fix the bug in auth.py",
            recent_files=["auth.py", "server.py"],
            strategy_weights=config.MODE_DEFAULTS["prompt_forge"],
        )
        assert result.should_inject is False

    def test_low_strategy_weight_prevents_injection(self):
        low_weights = dict(config.MODE_DEFAULTS["prompt_forge"])
        low_weights["specificity"] = 0.05
        result = analyze_prompt(
            prompt="fix bug",
            recent_files=["auth.py"],
            strategy_weights=low_weights,
        )
        assert result.should_inject is False

    def test_no_recent_files_no_injection(self):
        result = analyze_prompt(
            prompt="fix bug",
            recent_files=[],
            strategy_weights=config.MODE_DEFAULTS["prompt_forge"],
        )
        assert result.should_inject is False

    def test_result_confidence(self):
        result = analyze_prompt(
            prompt="fix",
            recent_files=["auth.py"],
            strategy_weights=config.MODE_DEFAULTS["prompt_forge"],
        )
        if result.should_inject:
            assert result.confidence >= config.AUTO_INJECT_CONFIDENCE_MIN

    def test_rule3_implementation_missing_constraints(self):
        """Long implementation prompt with action words but no constraints."""
        prompt = (
            "Implement the new authentication module with OAuth2 support, "
            "add rate limiting to all API endpoints, and create the database "
            "migration scripts for the user table schema changes"
        )
        weights = dict(config.MODE_DEFAULTS["prompt_forge"])
        weights["anti_patterns"] = 0.25
        result = analyze_prompt(prompt=prompt, recent_files=[], strategy_weights=weights)
        assert result.should_inject is True
        assert "PROMPT_FORGE" in result.injectable_text
        assert result.category == "anti_patterns"

    def test_rule3_suppressed_with_constraints(self):
        """Implementation prompt WITH constraint words should not fire."""
        prompt = (
            "Implement the new auth module with OAuth2 support but "
            "don't touch the existing middleware and avoid changing the user model"
        )
        weights = dict(config.MODE_DEFAULTS["prompt_forge"])
        weights["anti_patterns"] = 0.25
        result = analyze_prompt(prompt=prompt, recent_files=[], strategy_weights=weights)
        assert result.category != "anti_patterns"

    def test_rule3_short_prompt_skipped(self):
        """Short prompts should not trigger rule 3 even with action words."""
        result = analyze_prompt(
            prompt="add tests",
            recent_files=["auth.py"],
            strategy_weights=config.MODE_DEFAULTS["prompt_forge"],
        )
        assert result.category != "anti_patterns"

    def test_rule4_question_no_anchoring(self):
        """Question prompt with no file refs should suggest anchoring."""
        result = analyze_prompt(
            prompt="how does the auth work?",
            recent_files=["auth.py", "middleware.py"],
            strategy_weights=config.MODE_DEFAULTS["prompt_forge"],
        )
        assert result.should_inject is True
        assert "PROMPT_FORGE" in result.injectable_text
        assert "auth.py" in result.injectable_text

    def test_rule4_question_with_file_ref_skipped(self):
        """Question with file reference should not trigger rule 4."""
        result = analyze_prompt(
            prompt="how does auth.py work?",
            recent_files=["auth.py"],
            strategy_weights=config.MODE_DEFAULTS["prompt_forge"],
        )
        # Has file ref, so rule 4 shouldn't fire
        assert not result.should_inject or result.category != "specificity" or "Anchor" not in result.injectable_text


class TestAnalyzeStuckPattern:
    def test_fires_on_3_corrections(self):
        interactions = [
            Interaction(turn=i, user_prompt=f"turn {i}", user_correction=(i >= 3))
            for i in range(1, 6)
        ]
        result = analyze_stuck_pattern(interactions)
        assert result.should_inject is True
        assert "IDEA_REACTOR" in result.injectable_text
        assert "3 corrections" in result.injectable_text

    def test_no_fire_under_3_corrections(self):
        interactions = [
            Interaction(turn=1, user_prompt="turn 1", user_correction=True),
            Interaction(turn=2, user_prompt="turn 2", user_correction=True),
            Interaction(turn=3, user_prompt="turn 3", user_correction=False),
            Interaction(turn=4, user_prompt="turn 4", user_correction=False),
            Interaction(turn=5, user_prompt="turn 5", user_correction=False),
        ]
        result = analyze_stuck_pattern(interactions)
        assert result.should_inject is False

    def test_no_fire_with_few_interactions(self):
        interactions = [Interaction(turn=1, user_prompt="turn 1", user_correction=True)]
        result = analyze_stuck_pattern(interactions)
        assert result.should_inject is False

    def test_window_parameter(self):
        """Only the last N interactions should be considered."""
        interactions = [
            Interaction(turn=i, user_prompt=f"turn {i}", user_correction=True)
            for i in range(1, 11)
        ]
        # Window of 3: last 3 are corrections -> fires
        result = analyze_stuck_pattern(interactions, window=3)
        assert result.should_inject is True


class TestAnalyzeTokenWaste:
    def test_fires_on_repeated_reads(self):
        tools = [
            {"tool": "Read", "file": "/path/to/auth.py", "turn": i}
            for i in range(1, 5)
        ]
        result = analyze_token_waste(tools)
        assert result.should_inject is True
        assert "TOKEN_ECONOMIST" in result.injectable_text
        assert "auth.py" in result.injectable_text
        assert "4x" in result.injectable_text

    def test_no_fire_under_threshold(self):
        tools = [
            {"tool": "Read", "file": "/path/to/auth.py", "turn": 1},
            {"tool": "Read", "file": "/path/to/auth.py", "turn": 2},
        ]
        result = analyze_token_waste(tools)
        assert result.should_inject is False

    def test_ignores_non_read_tools(self):
        tools = [
            {"tool": "Edit", "file": "/path/to/auth.py", "turn": i}
            for i in range(1, 6)
        ]
        result = analyze_token_waste(tools)
        assert result.should_inject is False

    def test_empty_tools(self):
        result = analyze_token_waste([])
        assert result.should_inject is False

    def test_custom_threshold(self):
        tools = [
            {"tool": "Read", "file": "/path/to/auth.py", "turn": i}
            for i in range(1, 3)
        ]
        result = analyze_token_waste(tools, threshold=2)
        assert result.should_inject is True


class TestComplexityClassifier:
    def test_classify_mvp(self):
        assert classify_complexity("fix bug", []) == "mvp"
        assert classify_complexity("fix bug", ["file.py"]) == "mvp"

    def test_classify_mid(self):
        assert classify_complexity("add the endpoint and update tests", ["api.py", "test_api.py"]) == "mid"

    def test_classify_complex_by_uncertainty(self):
        assert classify_complexity("should I refactor the auth module?", []) == "complex"
        assert classify_complexity("which approach is better for the DB layer?", []) == "complex"

    def test_classify_complex_by_file_count(self):
        assert classify_complexity("update all configs", ["a.py", "b.py", "c.py"]) == "complex"

    def test_classify_complex_by_token_count(self):
        long_prompt = " ".join(["word"] * 201)
        assert classify_complexity(long_prompt, []) == "complex"

    def test_modulate_mvp_boosts(self):
        assert modulate_confidence(0.80, "mvp") == pytest.approx(0.88)

    def test_modulate_complex_suppresses(self):
        assert modulate_confidence(0.90, "complex") == pytest.approx(0.72)

    def test_modulate_caps_at_099(self):
        assert modulate_confidence(0.95, "mvp") == 0.99  # 0.95 * 1.1 = 1.045 -> capped

    def test_modulate_mid_unchanged(self):
        assert modulate_confidence(0.85, "mid") == pytest.approx(0.85)
