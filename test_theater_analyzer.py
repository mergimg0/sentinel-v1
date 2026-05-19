"""Test theater T1 — assertion-variety analyzer for Python test files.

Detects test files that look comprehensive but assert trivially. Three
signals:

1. Trivial assertions: ``assert True``, ``assert 1 == 1``, ``self.assertTrue(True)``
2. Pattern poverty: many tests with only one or two distinct assertion shapes
3. Self-comparison: ``assert x == x``

This analyzer is advisory only (severity=info). Test theater is suggestive,
not load-bearing — never auto-injects without human review. Confidence
threshold for ``should_inject`` is 0.6, matching the daemon's auto-inject
floor for advisory findings.

Python only. The AST-based approach does not generalize to TS/JS/Go/Rust
without per-language parsers; cross-language is out of scope for v1.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass


@dataclass
class TheaterFinding:
    """Compatible with adversarial.Finding shape via the same field names."""
    file_path: str
    test_count: int
    total_assertions: int
    trivial_assertion_count: int
    distinct_assertion_patterns: int
    confidence: float
    message: str = ""
    severity: str = "info"
    rule_name: str = "test_theater"
    category: str = "error_handling"
    evidence: str = ""

    @property
    def should_inject(self) -> bool:
        # Advisory only — never auto-inject. The daemon's confidence
        # threshold for auto-inject is 0.85+; this caps below that on
        # purpose so test_theater never fires without curation.
        return self.confidence >= 0.6 and self.confidence < 0.85

    @property
    def injectable_text(self) -> str:
        return (
            f"[SENTINEL:ORANGE_TEAM] Test theater suspected in "
            f"{self.file_path}: {self.test_count} tests, "
            f"{self.trivial_assertion_count}/{self.total_assertions} "
            f"trivial assertions, {self.distinct_assertion_patterns} "
            f"distinct patterns. Surface coverage may not reflect real coverage."
        )


# --- AST helpers ------------------------------------------------------------

def _is_constant_truthy(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and bool(node.value)


def _is_constant_falsy(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and not bool(node.value)


def _is_self_compare(node: ast.expr) -> bool:
    """``x == x`` or ``"y" == "y"`` — operands are AST-equal."""
    if not isinstance(node, ast.Compare):
        return False
    if len(node.comparators) != 1 or len(node.ops) != 1:
        return False
    if not isinstance(node.ops[0], ast.Eq):
        return False
    return ast.dump(node.left) == ast.dump(node.comparators[0])


def _is_trivial_assertion(node: ast.AST) -> bool:
    """Return True if this Assert or unittest assert call is a trivial one."""
    if isinstance(node, ast.Assert):
        return _is_constant_truthy(node.test) or _is_self_compare(node.test)

    if isinstance(node, ast.Call):
        name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        if not name or not node.args:
            return False
        if name == "assertTrue":
            return _is_constant_truthy(node.args[0])
        if name == "assertFalse":
            return _is_constant_falsy(node.args[0])
        if name in {"assertEqual", "assertNotEqual"} and len(node.args) >= 2:
            return ast.dump(node.args[0]) == ast.dump(node.args[1])
        if name == "assertIsNone":
            arg = node.args[0]
            return isinstance(arg, ast.Constant) and arg.value is None
    return False


def _assertion_pattern(node: ast.AST) -> str:
    """A coarse fingerprint for diversity counting.

    ``assert x == 1`` and ``assert x == 2`` share a pattern; ``assert x > 0``
    is different. unittest-style ``self.assertEqual(...)`` is one pattern
    regardless of the argument shapes.
    """
    if isinstance(node, ast.Assert):
        if isinstance(node.test, ast.Compare):
            ops = "/".join(type(op).__name__ for op in node.test.ops)
            return f"assert_cmp_{ops}"
        if isinstance(node.test, ast.Call):
            return "assert_call"
        return f"assert_{type(node.test).__name__}"
    if isinstance(node, ast.Call):
        name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        return f"call_{name}"
    return f"other_{type(node).__name__}"


def _is_assertion_call(node: ast.AST) -> bool:
    """A Call to a method named ``assertX`` (unittest) or ``expect`` (pytest-bdd)."""
    if not isinstance(node, ast.Call):
        return False
    name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
    if not isinstance(name, str):
        return False
    return name.startswith("assert") or name == "expect"


def _walk_test_functions(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test_") or node.name == "test":
                yield node


# --- Analyzer ---------------------------------------------------------------

def analyze_python_test_source(
    file_path: str, source: str,
) -> TheaterFinding | None:
    """Return a finding if test theater signals fire; None otherwise.

    The function never raises on bad input; SyntaxError on the test file
    yields None (we silently decline to analyze unparseable code rather
    than spam findings).
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None

    test_count = 0
    trivial = 0
    total = 0
    patterns: set[str] = set()
    examples: list[str] = []

    for fn in _walk_test_functions(tree):
        test_count += 1
        for child in ast.walk(fn):
            counted_here = False
            if isinstance(child, ast.Assert):
                total += 1
                counted_here = True
            elif _is_assertion_call(child):
                total += 1
                counted_here = True
            if not counted_here:
                continue
            patterns.add(_assertion_pattern(child))
            if _is_trivial_assertion(child):
                trivial += 1
                if len(examples) < 3:
                    try:
                        examples.append(ast.unparse(child))
                    except Exception:
                        pass

    if test_count == 0:
        return None

    trivial_ratio = trivial / max(total, 1)
    diversity_ratio = len(patterns) / max(total, 1)

    confidence = 0.0
    msg_parts: list[str] = []

    # Signal A — many tests, vanishingly few patterns
    if test_count >= 5 and len(patterns) <= 2:
        confidence = max(confidence, 0.8)
        msg_parts.append(
            f"{test_count} tests share only {len(patterns)} assertion patterns"
        )

    # Signal B — trivial assertions dominate
    if total >= 5 and trivial_ratio >= 0.5:
        confidence = max(confidence, 0.7)
        msg_parts.append(
            f"{trivial} of {total} assertions are trivial"
        )

    # Signal C — moderate volume with very low pattern diversity
    if total >= 10 and diversity_ratio < 0.2:
        confidence = max(confidence, 0.6)
        msg_parts.append(
            f"low assertion diversity ({len(patterns)}/{total})"
        )

    if confidence == 0.0:
        return None

    return TheaterFinding(
        file_path=file_path,
        test_count=test_count,
        total_assertions=total,
        trivial_assertion_count=trivial,
        distinct_assertion_patterns=len(patterns),
        confidence=confidence,
        message="; ".join(msg_parts),
        evidence=" | ".join(examples),
    )


def analyze_python_test_file(path: str) -> TheaterFinding | None:
    """Convenience wrapper that reads the file from disk."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            source = fh.read()
    except OSError:
        return None
    return analyze_python_test_source(path, source)
