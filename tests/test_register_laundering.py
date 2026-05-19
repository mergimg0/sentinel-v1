"""Tests for register_laundering — D2 detector.

Predicate A5: against the canonical orange_team:101 + adversarial.py
pair, the detector emits ≥4 verdict="missing" for {SQL injection, XSS,
command injection, hardcoded secrets} and 1 verdict="confirmed" for
"path traversal".
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from register_laundering import (  # noqa: E402
    Drift,
    _canonicalize,
    _classify,
    _collect_target_symbols,
    _extract_feature_claims,
    _split_features,
    check_doc_vs_code,
)


SENTINEL = Path.home() / ".claude" / "sentinel"


# --- Helpers ----------------------------------------------------------------

class TestCanonicalize:
    def test_lowercases(self):
        assert _canonicalize("Foo") == "foo"

    def test_strips_punctuation(self):
        assert _canonicalize("path-traversal") == "pathtraversal"

    def test_strips_spaces(self):
        assert _canonicalize("SQL injection") == "sqlinjection"


class TestSplitFeatures:
    def test_basic_split(self):
        out = _split_features("SQL injection, XSS, command injection")
        assert out == ["SQL injection", "XSS", "command injection"]

    def test_filters_too_short(self):
        out = _split_features("a, b, longer feature")
        assert "longer feature" in out
        # 1-char items get filtered (min length 2)
        assert "a" not in out


# --- Trigger extraction ----------------------------------------------------

class TestExtractFeatureClaims:
    def test_pre_form_backtick(self, tmp_path):
        doc = tmp_path / "x.md"
        doc.write_text("via `adversarial.py` (one, two, three)\n")
        out = _extract_feature_claims(doc)
        feats = sorted(f for f, _, _ in out)
        assert feats == ["one", "three", "two"]

    def test_pre_form_bare(self, tmp_path):
        doc = tmp_path / "x.md"
        doc.write_text("see adversarial.py (alpha, beta, gamma)\n")
        out = _extract_feature_claims(doc)
        targets = {tgt for _, _, tgt in out}
        assert "adversarial.py" in targets

    def test_post_form(self, tmp_path):
        doc = tmp_path / "x.md"
        doc.write_text("(alpha, beta, gamma) per `module.py`\n")
        out = _extract_feature_claims(doc)
        feats = sorted(f for f, _, _ in out)
        assert feats == ["alpha", "beta", "gamma"]

    def test_no_match_when_doc_has_no_filename(self, tmp_path):
        doc = tmp_path / "x.md"
        doc.write_text("(alpha, beta)\n")
        assert _extract_feature_claims(doc) == []

    def test_line_numbers_recorded(self, tmp_path):
        doc = tmp_path / "x.md"
        doc.write_text("\n\n`adversarial.py` (one, two)\n")
        out = _extract_feature_claims(doc)
        for _, line, _ in out:
            assert line == 3


# --- AST symbol collection -------------------------------------------------

class TestCollectTargetSymbols:
    def test_collects_function_and_class_names(self, tmp_path):
        f = tmp_path / "x.py"
        f.write_text(
            "class Foo:\n    def bar(self): pass\n"
            "def baz(): pass\n"
        )
        symbols = _collect_target_symbols(f)
        assert "Foo" in symbols
        assert "bar" in symbols
        assert "baz" in symbols

    def test_collects_dict_keys(self, tmp_path):
        f = tmp_path / "x.py"
        f.write_text(
            'RULES = [{"name": "rule_alpha", "category": "security"},\n'
            '         {"name": "rule_beta",  "category": "edge_cases"}]\n'
        )
        symbols = _collect_target_symbols(f)
        # Dict KEYS only; for the nested-dict shape they're ast.Constant strings.
        assert "name" in symbols or "category" in symbols

    def test_collects_long_string_literals(self, tmp_path):
        f = tmp_path / "x.py"
        f.write_text('MSG = "a long enough string here"\n')
        symbols = _collect_target_symbols(f)
        assert any("long enough" in s for s in symbols)

    def test_skips_short_string_literals(self, tmp_path):
        f = tmp_path / "x.py"
        f.write_text('SHORT = "tiny"\n')
        symbols = _collect_target_symbols(f)
        assert "tiny" not in symbols

    def test_handles_syntax_error(self, tmp_path):
        f = tmp_path / "x.py"
        f.write_text("def def def\n")
        assert _collect_target_symbols(f) == []


# --- Classification --------------------------------------------------------

class TestClassify:
    def test_missing_when_first_token_absent(self):
        verdict, _ = _classify("SQL injection", ["network_binding", "debug_mode"])
        assert verdict == "missing"

    def test_confirmed_when_all_tokens_present(self):
        verdict, evidence = _classify(
            "path traversal",
            ["no_path_validation", "directory traversal warning"],
        )
        assert verdict == "confirmed"
        assert evidence  # at least one evidence item

    def test_partial_when_first_present_others_absent(self):
        verdict, _ = _classify(
            "path validation magic",
            ["no_path_validation", "validate_token"],
        )
        # path → present (in no_path_validation), validation → present,
        # magic → absent → partial.
        assert verdict == "partial"

    def test_stopwords_only_yields_missing(self):
        # Feature reduces to no significant tokens.
        verdict, _ = _classify("the and or", ["network_binding"])
        assert verdict == "missing"


# --- A5 — canonical drift case ---------------------------------------------

# The pre-fix orange_team:101 line. Preserved as an inline fixture so the
# A5 predicate stays verifiable after step 9 lands the doc correction.
PRE_FIX_DRIFT_LINE = (
    "- DEDUPLICATION: The daemon runs its own auto-analyzers on every "
    "post_tool event. Specifically for Orange Team, the daemon already "
    "detects: **vulnerability patterns via `adversarial.py`** "
    "(SQL injection, XSS, command injection, hardcoded secrets, path "
    "traversal). Don't re-detect these — instead, contextualize and "
    "assess severity.\n"
)


class TestA5CanonicalCase:
    """The acceptance predicate that motivates D2.

    The pre-step-9 drift case is replayed against an inline fixture so
    the test continues to verify the detector after the live CLAUDE.md
    is corrected. A separate post-fix assertion confirms that the
    actual in-tree file is now clean.
    """

    def test_pre_fix_emits_at_least_4_missing_drifts(self, tmp_path):
        doc = tmp_path / "CLAUDE.md"
        doc.write_text(PRE_FIX_DRIFT_LINE)
        target = SENTINEL / "adversarial.py"
        drifts = check_doc_vs_code(doc, target)
        missing_features = {
            d.claimed_feature.lower()
            for d in drifts
            if d.verdict == "missing"
        }
        canonical_missing = {
            "sql injection",
            "xss",
            "command injection",
            "hardcoded secrets",
        }
        hits = canonical_missing & missing_features
        assert len(hits) >= 4, (
            f"expected ≥4 of {canonical_missing} as missing, "
            f"got missing={missing_features}, hits={hits}"
        )

    def test_pre_fix_path_traversal_is_confirmed(self, tmp_path):
        doc = tmp_path / "CLAUDE.md"
        doc.write_text(PRE_FIX_DRIFT_LINE)
        target = SENTINEL / "adversarial.py"
        drifts = check_doc_vs_code(doc, target)
        confirmed_lc = {
            d.claimed_feature.lower()
            for d in drifts
            if d.verdict == "confirmed"
        }
        assert "path traversal" in confirmed_lc

    def test_post_fix_live_doc_has_zero_missing(self):
        # Step 9 outcome — the live doc, after correction, must produce
        # zero verdict="missing" against adversarial.py.
        doc = SENTINEL / "modes" / "orange_team" / "prompt.md"
        assert doc.exists(), f"fixture file missing: {doc}"
        target = SENTINEL / "adversarial.py"
        drifts = check_doc_vs_code(doc, target)
        missing = [d for d in drifts if d.verdict == "missing"]
        assert missing == [], (
            f"expected zero missing on the live (post-fix) doc, "
            f"got: {[d.claimed_feature for d in missing]}"
        )

    def test_drifts_are_drift_dataclasses(self):
        doc = SENTINEL / "modes" / "orange_team" / "prompt.md"
        assert doc.exists(), f"fixture file missing: {doc}"
        target = SENTINEL / "adversarial.py"
        drifts = check_doc_vs_code(doc, target)
        # Phase 6: assert the live doc actually exercises the detector,
        # not a vacuous pass against a non-existent doc.
        assert drifts, f"detector returned no drifts on live doc {doc}"
        for d in drifts:
            assert isinstance(d, Drift)
            assert d.verdict in ("confirmed", "partial", "missing")


# --- D2 hardening (SPEC_D2_HARDENING) -------------------------------------

class TestD2HardeningExtractionFilter:
    """A1-A3: false-extractions found by the OT pre-mortem must no
    longer fire after D2 hardening's extraction filter lands."""

    def _target_py(self, tmp_path):
        f = tmp_path / "target.py"
        f.write_text("def main():\n    return 0\n")
        return f

    def test_a1_filename_in_parens_does_not_extract(self, tmp_path):
        # Real shape from modes/red_team/prompt.md:13
        # "The gate (`red_team_gate.py`) produces verdict text."
        # The parens contain a filename, NOT a feature list.
        doc = tmp_path / "doc.md"
        doc.write_text(
            "The renderer (`red_team_renderer.py`) produces deterministic text.\n"
        )
        target = self._target_py(tmp_path)
        drifts = check_doc_vs_code(doc, target)
        assert drifts == [], (
            f"filename-in-parens should not extract; got {drifts}"
        )

    def test_a1_bare_filename_in_parens_does_not_extract(self, tmp_path):
        # Same shape but without backticks.
        doc = tmp_path / "doc.md"
        doc.write_text(
            "see target.py (red_team_gate.py) for context\n"
        )
        target = self._target_py(tmp_path)
        drifts = check_doc_vs_code(doc, target)
        assert drifts == []

    def test_a2_function_signature_does_not_extract(self, tmp_path):
        # Real shape from modes/red_team/prompt.md:125
        # "verify_findings(source_text: str, findings: list[dict])"
        # The colon-bearing content is a function signature, not a feature list.
        doc = tmp_path / "doc.md"
        doc.write_text(
            "API: `target.py` (source_text: str, findings: list[dict])\n"
        )
        target = self._target_py(tmp_path)
        drifts = check_doc_vs_code(doc, target)
        assert drifts == [], (
            f"function-signature should not extract; got {drifts}"
        )

    def test_a3_absolute_path_does_not_extract(self, tmp_path):
        # Real shape from modes/idea_reactor/prompt.md
        doc = tmp_path / "doc.md"
        doc.write_text(
            "see target.py (/Users/mghome/.claude/sentinel/heuristics.py)\n"
        )
        target = self._target_py(tmp_path)
        drifts = check_doc_vs_code(doc, target)
        assert drifts == []

    def test_a3_tilde_path_does_not_extract(self, tmp_path):
        doc = tmp_path / "doc.md"
        doc.write_text(
            "config in target.py (~/somewhere/file.txt)\n"
        )
        target = self._target_py(tmp_path)
        drifts = check_doc_vs_code(doc, target)
        assert drifts == []


class TestD2HardeningNumericQualifier:
    """A4: a feature whose leading significant token is pure-numeric
    (e.g., '>500 lines') must NOT classify as confirmed even if the
    digits coincidentally substring-match somewhere."""

    def test_a4_numeric_leading_qualifier_not_confirmed(self, tmp_path):
        # Target file contains "500" coincidentally (in a constant) but
        # nothing related to "lines".
        target = tmp_path / "target.py"
        target.write_text(
            'TIMEOUT_MS = 500\n'
            'PORT = 8080\n'
            'def main(): return TIMEOUT_MS\n'
        )
        # Trigger pattern: feature inside parens adjacent to filename.
        doc = tmp_path / "doc.md"
        doc.write_text(
            "the helper at `target.py` (>500 lines)\n"
        )
        drifts = check_doc_vs_code(doc, target)
        # If extraction fires at all, the verdict must be missing or partial,
        # never confirmed. (D2 hardening may also reject the extraction
        # entirely depending on implementation; both are acceptable.)
        for d in drifts:
            assert d.verdict != "confirmed", (
                f"numeric leading qualifier should not produce confirmed; got {d}"
            )

    def test_a4_alphanumeric_version_qualifier_still_classifies(self, tmp_path):
        # Negative regression: "v2" (alphanumeric) should NOT be filtered
        # — it's a legitimate qualifier when paired with code symbols.
        target = tmp_path / "target.py"
        target.write_text(
            "class V2StreamingPipeline:\n    pass\n"
            "def streaming_handler(): pass\n"
        )
        doc = tmp_path / "doc.md"
        doc.write_text("the API at `target.py` (v2 streaming pipeline)\n")
        drifts = check_doc_vs_code(doc, target)
        # We expect SOMETHING to extract here — it's a legitimate feature shape.
        assert len(drifts) >= 1


class TestD2HardeningPluralization:
    """A5: doc claim with plural form must canonical-match a singular
    code symbol (and vice versa)."""

    def test_a5_plural_doc_matches_singular_code(self, tmp_path):
        target = tmp_path / "target.py"
        target.write_text(
            "def missing_cuda_guard():\n"
            "    pass\n"
        )
        doc = tmp_path / "doc.md"
        # Note "guards" in the doc; "guard" in the code.
        doc.write_text(
            "the analyzer at `target.py` (missing CUDA guards)\n"
        )
        drifts = check_doc_vs_code(doc, target)
        # Find the drift for "missing CUDA guards"
        matches = [d for d in drifts if d.claimed_feature.lower() == "missing cuda guards"]
        assert matches, f"expected drift for 'missing CUDA guards'; got {drifts}"
        assert matches[0].verdict == "confirmed", (
            f"plural-vs-singular should canonical-match; got {matches[0].verdict}"
        )

    def test_a5_singular_doc_matches_plural_code(self, tmp_path):
        target = tmp_path / "target.py"
        target.write_text(
            "ALLOWED_TOKENS = ['admin', 'user']\n"
            "def validate_token(): pass\n"
        )
        doc = tmp_path / "doc.md"
        doc.write_text(
            "the auth at `target.py` (token validation)\n"
        )
        drifts = check_doc_vs_code(doc, target)
        matches = [d for d in drifts if d.claimed_feature.lower() == "token validation"]
        assert matches, f"expected drift for 'token validation'; got {drifts}"
        # token → tokens (in code), validation → validate (in code via stem)
        # The pluralization logic only handles trailing-s; "validate" vs
        # "validation" differs by suffix not handled. So result is partial
        # or confirmed depending on whether "validate" hits validation.
        assert matches[0].verdict in ("confirmed", "partial")


# --- A6: canonical drift smoke (no regression) -----------------------------

class TestD2HardeningCanonicalRegression:
    def test_a6_orange_team_canonical_still_clean(self):
        doc = SENTINEL / "modes" / "orange_team" / "prompt.md"
        assert doc.exists(), f"fixture file missing: {doc}"
        target = SENTINEL / "adversarial.py"
        drifts = check_doc_vs_code(doc, target)
        assert drifts, f"detector returned no drifts on canonical doc {doc}"
        missing = [d for d in drifts if d.verdict == "missing"]
        assert missing == [], (
            f"D2 hardening must not regress orange_team:101 fix; "
            f"missing={[d.claimed_feature for d in missing]}"
        )
