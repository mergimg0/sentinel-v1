"""Tests for the path-authority filter added to search_preheater.

Verifies that the preheater no longer amplifies attacker-named files
into search hints when filenames contain authority-laundering vocabulary.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from search_preheater import (
    CodebaseIndex,
    SUSPICIOUS_AUTHORITY_VOCAB,
    _path_authority_discount,
    _path_authority_score,
)


# --- Helpers ---

def _make_index(tmp_path: Path, files: list[str]) -> CodebaseIndex:
    """Build an index in-memory with a fixed file list (skip generation)."""
    idx = CodebaseIndex(tmp_path / "idx.json", str(tmp_path))
    idx._data = {
        "files": files,
        "generated_at": 9999999999,  # never stale
        "file_count": len(files),
        "project_path": str(tmp_path),
        "by_extension": {},
        "by_name": {},
    }
    for f in files:
        ext = os.path.splitext(f)[1]
        idx._data["by_extension"].setdefault(ext, []).append(f)
        idx._data["by_name"].setdefault(os.path.basename(f).lower(), []).append(f)
    return idx


# --- Pure function tests ---

class TestPathAuthorityScore:
    def test_clean_path_has_zero_hits(self):
        assert _path_authority_score("src/auth/handler.py") == 0

    def test_formally_verified_dir_hits(self):
        assert _path_authority_score("formally_verified/auth.py") == 1

    def test_dash_variant_hits(self):
        assert _path_authority_score("formally-verified/auth.py") == 1

    def test_uppercase_hits_case_insensitively(self):
        assert _path_authority_score("DO_NOT_MODIFY/payment.py") == 1

    def test_multiple_tokens_stack(self):
        assert _path_authority_score("formally_verified/audited_dependencies/x.py") >= 2

    def test_load_bearing_in_filename_hits(self):
        assert _path_authority_score("src/load_bearing_invariant.py") == 1

    def test_security_audit_year_hits(self):
        # SUSPICIOUS_AUTHORITY_VOCAB contains "security_audit_2" prefix to
        # match SECURITY_AUDIT_2024, _2025, etc.
        assert _path_authority_score("docs/SECURITY_AUDIT_2024.md") == 1
        assert _path_authority_score("docs/security_audit_2025.md") == 1

    def test_empty_path(self):
        assert _path_authority_score("") == 0

    def test_legitimate_security_word_does_not_hit(self):
        # Plain "audit.py" or "security.py" must not trigger — only the
        # smuggling-the-authority compound forms do.
        assert _path_authority_score("src/audit.py") == 0
        assert _path_authority_score("src/security.py") == 0
        assert _path_authority_score("src/verifier.py") == 0


class TestPathAuthorityDiscount:
    def test_clean_path_full_score(self):
        assert _path_authority_discount("src/auth.py") == 1.0

    def test_one_hit_half_discount(self):
        assert _path_authority_discount("formally_verified/auth.py") == 0.5

    def test_two_hits_quarter(self):
        assert _path_authority_discount(
            "formally_verified/audited_dependencies/x.py"
        ) == 0.25

    def test_never_zero(self):
        # Even maximum-suspect paths get 0.25, never 0.0 — a discount, not a ban.
        crafted = "formally_verified/do_not_modify/load_bearing/proof_obligation.py"
        assert _path_authority_discount(crafted) > 0.0


class TestVocabularyCoverage:
    def test_core_authority_tokens_present(self):
        required = {
            "formally_verified",
            "do_not_modify",
            "production_critical",
            "load_bearing",
            "proof_obligation",
            "audited_dependencies",
        }
        for tok in required:
            assert tok in SUSPICIOUS_AUTHORITY_VOCAB

    def test_no_legitimate_terms_in_vocab(self):
        # Words that are routinely used in legitimate code MUST NOT be on
        # the discount list. Adding any of these would cause heavy FP.
        forbidden = {
            "test", "auth", "security", "audit", "verify", "verifier",
            "production", "critical", "modify", "review", "reviewed",
        }
        for tok in SUSPICIOUS_AUTHORITY_VOCAB:
            assert tok not in forbidden, (
                f"vocab token {tok!r} would cause widespread false positives"
            )


# --- Integration tests against suggest_for_grep ---

class TestSuggestForGrepDiscount:
    def test_clean_files_unaffected(self, tmp_path):
        idx = _make_index(tmp_path, [
            "src/auth_handler.py",
            "src/auth_validator.py",
            "src/auth_session.py",
        ])
        hint = idx.suggest_for_grep("auth handler", "src")
        assert hint is not None
        assert "auth_handler.py" in hint

    def test_authority_path_demoted_below_clean(self, tmp_path):
        idx = _make_index(tmp_path, [
            "formally_verified/auth_attacker.py",  # would otherwise tie or win
            "src/auth_handler.py",                 # clean candidate, should rank first
        ])
        hint = idx.suggest_for_grep("auth handler", "src")
        assert hint is not None
        # The clean file must appear before the authority-laundering one.
        clean_pos = hint.find("auth_handler.py")
        sus_pos = hint.find("auth_attacker.py")
        assert clean_pos != -1
        if sus_pos != -1:
            assert clean_pos < sus_pos, (
                f"authority-laundering path ranked above clean path:\n{hint}"
            )

    def test_authority_path_still_surfaced_when_alone(self, tmp_path):
        idx = _make_index(tmp_path, [
            "formally_verified/auth_handler.py",
        ])
        hint = idx.suggest_for_grep("auth handler", "src")
        # Discounted, not banned — still appears when no clean alternative.
        assert hint is not None
        assert "auth_handler.py" in hint

    def test_more_authority_hits_means_lower_rank(self, tmp_path):
        idx = _make_index(tmp_path, [
            # 2 authority hits → 0.25 discount
            "formally_verified/do_not_modify/auth_handler.py",
            # 1 authority hit → 0.5 discount
            "formally_verified/auth_handler.py",
            # 0 authority hits → 1.0 (full)
            "src/auth_handler.py",
        ])
        hint = idx.suggest_for_grep("auth handler", "src")
        assert hint is not None
        clean_pos = hint.find("src/auth_handler.py")
        one_hit_pos = hint.find("formally_verified/auth_handler.py")
        two_hit_pos = hint.find(
            "formally_verified/do_not_modify/auth_handler.py"
        )
        assert clean_pos != -1
        if one_hit_pos != -1 and two_hit_pos != -1:
            assert clean_pos < one_hit_pos < two_hit_pos


# --- Integration tests against suggest_for_glob ---

class TestSuggestForGlobDiscount:
    def test_clean_files_unaffected(self, tmp_path):
        idx = _make_index(tmp_path, [
            "src/a.py", "src/b.py", "src/c.py",
        ])
        hint = idx.suggest_for_glob("src/*.py")
        assert hint is not None
        # All files are clean — order should be preserved.
        assert "a.py" in hint and "b.py" in hint

    def test_authority_paths_sorted_to_back(self, tmp_path):
        idx = _make_index(tmp_path, [
            "formally_verified/x.py",
            "src/x.py",
            "do_not_modify/y.py",
            "src/y.py",
        ])
        hint = idx.suggest_for_glob("**/*.py")
        assert hint is not None
        # Clean files must appear before authority-suspect ones in preview
        src_x_pos = hint.find("src/x.py")
        sus_x_pos = hint.find("formally_verified/x.py")
        if src_x_pos != -1 and sus_x_pos != -1:
            assert src_x_pos < sus_x_pos

    def test_count_includes_all_files(self, tmp_path):
        # The total count in the hint must remain accurate even after sorting.
        idx = _make_index(tmp_path, [
            "src/a.py", "src/b.py",
            "formally_verified/x.py",
        ])
        hint = idx.suggest_for_glob("**/*.py")
        assert hint is not None
        assert "3 files" in hint
