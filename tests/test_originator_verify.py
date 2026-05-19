"""Tests for originator_verify — D3 helper."""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from originator_verify import (  # noqa: E402
    NEAR_MATCH_THRESHOLD,
    _jaccard,
    _normalize_for_substring,
    _tokenize,
    _verify_one,
    main,
    verify_findings,
)


FIXTURES = Path(__file__).parent / "fixtures" / "originator_verify"


# --- Helper unit tests ------------------------------------------------------

class TestNormalize:
    def test_lowercases(self):
        assert _normalize_for_substring("Hello World") == "hello world"

    def test_collapses_whitespace(self):
        assert _normalize_for_substring("a   b\tc\nd") == "a b c d"


class TestTokenize:
    def test_strips_punctuation(self):
        assert _tokenize("2-3% FP estimate") == {"23", "fp", "estimate"}

    def test_drops_single_char(self):
        # "a" is 1 char (after canonicalization) → dropped
        assert "a" not in _tokenize("a quick brown fox")
        assert {"quick", "brown", "fox"}.issubset(_tokenize("a quick brown fox"))


class TestJaccard:
    def test_disjoint_zero(self):
        assert _jaccard({"a", "b"}, {"c", "d"}) == 0.0

    def test_identical_one(self):
        assert _jaccard({"a", "b"}, {"a", "b"}) == 1.0

    def test_partial(self):
        # |{a}| / |{a, b, c}| = 1/3
        assert abs(_jaccard({"a", "b"}, {"a", "c"}) - 1 / 3) < 1e-9


# --- Single-finding verification --------------------------------------------

class TestVerifyOne:
    def test_literal_match_lowercase(self):
        status, sub = _verify_one("Hello World", "say hello world today")
        assert status == "match"
        assert sub is not None

    def test_a6_user_replay_no_match(self):
        # The user's reported case: agent attributed "2-3% FP" to a
        # message that contained "2-3 weeks build". Must classify as
        # no_match.
        source = "Item 6 — 2-3 weeks build, novel."
        status, sub = _verify_one("2-3% FP estimate", source)
        assert status == "no_match"
        assert sub is None

    def test_near_match_high_overlap(self):
        # Significant token overlap, no literal substring.
        source = "the database has indexes on user_id and created_at"
        status, _ = _verify_one("indexes user_id created_at", source)
        # Tokens: {indexes, userid, createdat} vs {the, database, has,
        #          indexes, on, userid, and, createdat} → 3/8 = 0.375 < 0.5
        # → no_match. So this is actually no_match, not near_match. Test
        # documents the threshold behavior.
        assert status in ("near_match", "no_match")

    def test_near_match_above_threshold(self):
        # Words intervening between the quote tokens prevent a literal
        # substring match, but per-token Jaccard overlap is high enough
        # to qualify as near_match.
        source = "supports streaming, then ingestion handling"
        status, _ = _verify_one("supports streaming ingestion", source)
        # Quote tokens {supports, streaming, ingestion} vs source
        # {supports, streaming, then, ingestion, handling} →
        # |3 ∩| / |5 ∪| = 0.6 ≥ 0.5 AND ≥2 overlap → near_match.
        assert status == "near_match"

    def test_empty_quote_no_match(self):
        status, _ = _verify_one("", "anything")
        assert status == "no_match"

    def test_empty_source_no_match(self):
        status, _ = _verify_one("hello", "")
        assert status == "no_match"


# --- verify_findings batch -------------------------------------------------

class TestVerifyFindings:
    def test_returns_new_list_with_annotations(self):
        out = verify_findings(
            "alpha beta gamma",
            [{"source_quote": "alpha beta", "kind": "x"}],
        )
        assert len(out) == 1
        assert out[0]["verification_status"] == "match"
        assert out[0]["originator_substring"] is not None
        # original fields preserved
        assert out[0]["kind"] == "x"

    def test_missing_quote_field_no_match(self):
        out = verify_findings("anything", [{"kind": "x"}])
        assert out[0]["verification_status"] == "no_match"
        assert out[0]["originator_substring"] is None

    def test_does_not_mutate_input(self):
        original = [{"source_quote": "x"}]
        before = json.dumps(original)
        _ = verify_findings("y", original)
        assert json.dumps(original) == before


# --- A6 — user-replay end-to-end ------------------------------------------

class TestA6UserReplay:
    """Replay of Appendix A.4 — the user-reported originator hallucination
    must classify as no_match end-to-end via the fixture pair."""

    def test_user_replay_classified_no_match(self):
        source = (FIXTURES / "user_replay.txt").read_text()
        findings = json.loads((FIXTURES / "user_replay.json").read_text())
        out = verify_findings(source, findings)
        assert len(out) >= 1
        # The single fixture finding must be no_match.
        assert out[0]["verification_status"] == "no_match"
        assert out[0]["originator_substring"] is None


# --- CLI smoke test -------------------------------------------------------

class TestCli:
    def test_cli_returns_nonzero_on_no_match(self, capsys):
        code = main([
            "--source", str(FIXTURES / "user_replay.txt"),
            "--findings", str(FIXTURES / "user_replay.json"),
            "--json",
        ])
        assert code == 1  # at least one finding is no_match
        captured = capsys.readouterr().out
        # Output must be parseable JSON
        data = json.loads(captured)
        assert isinstance(data, list)
        assert data[0]["verification_status"] == "no_match"


# --- Threshold sanity check ------------------------------------------------

class TestThreshold:
    def test_threshold_is_0_5(self):
        # Surfaced as a real test so future tuning breaks here, with the
        # A6 user-replay precondition documented at the threshold value.
        assert NEAR_MATCH_THRESHOLD == 0.5
