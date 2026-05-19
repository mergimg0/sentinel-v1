"""Tests for test_theater_analyzer."""

import ast
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from test_theater_analyzer import (  # noqa: E402
    TheaterFinding,
    analyze_python_test_source,
    _is_self_compare,
    _is_trivial_assertion,
)


# --- Trivial-assertion detection (unit) -------------------------------------

def _parse_stmt(src: str) -> Any:
    return ast.parse(src).body[0]


def _parse_expr(src: str) -> Any:
    return ast.parse(src).body[0].value  # type: ignore[attr-defined]


class TestIsTrivialAssertion:
    def test_assert_true_is_trivial(self):
        assert _is_trivial_assertion(_parse_stmt("assert True"))

    def test_assert_one_eq_one(self):
        assert _is_trivial_assertion(_parse_stmt("assert 1 == 1"))

    def test_assert_string_self_compare(self):
        assert _is_trivial_assertion(_parse_stmt('assert "x" == "x"'))

    def test_assert_real_compare_not_trivial(self):
        assert not _is_trivial_assertion(_parse_stmt("assert x == 1"))

    def test_unittest_assert_true_with_true(self):
        assert _is_trivial_assertion(_parse_expr("self.assertTrue(True)"))

    def test_unittest_assert_false_with_false(self):
        assert _is_trivial_assertion(_parse_expr("self.assertFalse(False)"))

    def test_unittest_assert_equal_self(self):
        assert _is_trivial_assertion(_parse_expr("self.assertEqual(1, 1)"))

    def test_unittest_assert_equal_real(self):
        assert not _is_trivial_assertion(_parse_expr("self.assertEqual(x, 1)"))

    def test_unittest_assert_is_none_with_none(self):
        assert _is_trivial_assertion(_parse_expr("self.assertIsNone(None)"))


class TestIsSelfCompare:
    def test_same_var(self):
        assert _is_self_compare(_parse_expr("x == x"))

    def test_different_var(self):
        assert not _is_self_compare(_parse_expr("x == y"))

    def test_self_lt_not_self_compare(self):
        # We only flag Eq self-compare, not Lt or others.
        assert not _is_self_compare(_parse_expr("x < x"))


# --- Analyzer fixtures: real-shaped good and bad test files -----------------

# Real-quality test file: diverse assertion shapes, real comparisons.
GOOD_TEST_FILE = """
def test_addition():
    assert 1 + 1 == 2

def test_subtraction():
    assert 5 - 3 == 2

def test_division_by_zero():
    import pytest
    with pytest.raises(ZeroDivisionError):
        _ = 1 / 0

def test_list_membership():
    assert 3 in [1, 2, 3]

def test_string_starts_with():
    assert "hello world".startswith("hello")

def test_isinstance_check():
    assert isinstance(42, int)

def test_length():
    assert len([1, 2, 3]) == 3
"""

# Test theater: 8 tests, all trivial.
THEATER_TEST_FILE = """
def test_one():
    assert True

def test_two():
    assert 1 == 1

def test_three():
    assert "a" == "a"

def test_four():
    assert True

def test_five():
    assert 2 == 2

def test_six():
    assert True

def test_seven():
    assert True

def test_eight():
    assert True
"""

# Pattern poverty: 10 tests, every assertion is the same shape (Eq compare).
PATTERN_POVERTY_FILE = """
def test_a(): assert x == 1
def test_b(): assert x == 2
def test_c(): assert x == 3
def test_d(): assert x == 4
def test_e(): assert x == 5
def test_f(): assert x == 6
def test_g(): assert x == 7
def test_h(): assert x == 8
def test_i(): assert x == 9
def test_j(): assert x == 10
"""


# --- Whole-file analyzer tests ---------------------------------------------

class TestAnalyzerOnGoodFile:
    def test_quality_file_has_no_finding(self):
        finding = analyze_python_test_source("good.py", GOOD_TEST_FILE)
        assert finding is None, (
            "quality test file falsely flagged as theater: "
            f"{finding.message if finding else ''}"
        )

    def test_empty_input_returns_none(self):
        assert analyze_python_test_source("empty.py", "") is None

    def test_no_test_functions_returns_none(self):
        # Module with regular functions but no test_* — analyzer should skip.
        src = "def add(x, y):\n    return x + y\n"
        assert analyze_python_test_source("notest.py", src) is None

    def test_syntax_error_returns_none(self):
        assert analyze_python_test_source("broken.py", "def def def") is None


class TestAnalyzerOnTheaterFile:
    def test_flags_trivial_dominance(self):
        finding = analyze_python_test_source("theater.py", THEATER_TEST_FILE)
        assert finding is not None
        assert finding.confidence >= 0.7
        # Trivial assertions should be the majority.
        assert finding.trivial_assertion_count >= 5
        assert finding.test_count == 8

    def test_finding_is_advisory_severity(self):
        finding = analyze_python_test_source("theater.py", THEATER_TEST_FILE)
        assert finding is not None
        assert finding.severity == "info"

    def test_finding_does_not_auto_inject(self):
        # Confidence is high enough to surface but capped below the daemon's
        # auto-inject floor; should_inject must be true for advisory pickup.
        finding = analyze_python_test_source("theater.py", THEATER_TEST_FILE)
        assert finding is not None
        # Bandpass: should_inject is True for advisory range only
        assert (finding.confidence >= 0.6) and (finding.confidence < 0.85)

    def test_injectable_text_mentions_theater(self):
        finding = analyze_python_test_source("theater.py", THEATER_TEST_FILE)
        assert finding is not None
        text = finding.injectable_text
        assert "test theater" in text.lower()
        assert "theater.py" in text


class TestAnalyzerOnPatternPoverty:
    def test_flags_pattern_poverty(self):
        finding = analyze_python_test_source("poverty.py", PATTERN_POVERTY_FILE)
        assert finding is not None
        # 10 tests, only one assertion pattern (assert_cmp_Eq) — strong signal.
        assert finding.distinct_assertion_patterns <= 2
        assert finding.test_count == 10
        assert finding.confidence >= 0.6


# --- Field shape compatibility ---------------------------------------------

class TestFindingShapeCompatibility:
    """The TheaterFinding must expose the same fields adversarial.Finding
    uses, so the daemon's existing injection pipeline can consume it."""

    def test_required_fields_present(self):
        f = TheaterFinding(
            file_path="x.py",
            test_count=1,
            total_assertions=1,
            trivial_assertion_count=1,
            distinct_assertion_patterns=1,
            confidence=0.7,
        )
        for field_name in (
            "rule_name", "message", "severity", "category",
            "confidence", "evidence", "should_inject", "injectable_text",
        ):
            assert hasattr(f, field_name), field_name

    def test_severity_is_info_by_default(self):
        f = TheaterFinding(
            file_path="x.py", test_count=1, total_assertions=1,
            trivial_assertion_count=1, distinct_assertion_patterns=1,
            confidence=0.7,
        )
        assert f.severity == "info"

    def test_should_inject_off_when_low_confidence(self):
        f = TheaterFinding(
            file_path="x.py", test_count=1, total_assertions=1,
            trivial_assertion_count=0, distinct_assertion_patterns=1,
            confidence=0.4,
        )
        assert not f.should_inject

    def test_should_inject_off_when_too_confident(self):
        # Above the auto-inject floor, the analyzer steps back to manual review.
        f = TheaterFinding(
            file_path="x.py", test_count=1, total_assertions=1,
            trivial_assertion_count=0, distinct_assertion_patterns=1,
            confidence=0.95,
        )
        assert not f.should_inject
