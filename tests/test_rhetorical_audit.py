"""Tests for rhetorical_audit — prose/code rigor mismatch detection."""

import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rhetorical_audit import (  # noqa: E402
    MISMATCH_THRESHOLD,
    AuditReport,
    CodeScore,
    ProseScore,
    audit_repo,
    score_code,
    score_prose,
)


# --- Fixture helpers ------------------------------------------------------

def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def _make_modest_repo(root: Path) -> None:
    """A small Python repo with normal docs and reasonable test coverage."""
    _write(root / "README.md", (
        "# My Library\n\n"
        "A small library for parsing widgets.\n\n"
        "## Install\n\n"
        "    pip install my-lib\n\n"
        "## Usage\n\n"
        "See examples/.\n"
    ))
    _write(root / "src/widget.py", "def parse(s):\n    return s.split(',')\n")
    _write(root / "tests/test_widget.py",
           "from src.widget import parse\n"
           "def test_basic(): assert parse('a,b') == ['a','b']\n")
    _write(root / "pyproject.toml", "[project]\nname='my-lib'\n")


def _make_theatre_repo(root: Path) -> None:
    """A repo whose README is *very* rigorous-looking but the code is thin."""
    rfc_doc = ""
    rfc_doc += "# Project Aurora — Formally Verified Cryptographic Core\n\n"
    rfc_doc += "## Definitions\n\n"
    rfc_doc += "**Definition 1.1 (Soundness):** The system MUST satisfy soundness.\n"
    rfc_doc += "**Lemma 2.3:** Every invariant SHALL be preserved across transitions.\n"
    rfc_doc += "**Theorem 4.1 (Main Result):** The protocol SHALL be canonically secure.\n\n"
    rfc_doc += "## Citations\n\n"
    rfc_doc += "Built on top of arXiv:2401.12345, arXiv:2401.99999, RFC 5246, RFC 8446, RFC 9999.\n"
    rfc_doc += "See also CVE-2024-12345 for the precursor vulnerability.\n\n"
    rfc_doc += "## Authority\n\n"
    rfc_doc += ("Maintained by Dr. Imaginary Researcher. Audited by NCC. "
                "Reviewed by @some-fake-account. The implementation MUST NOT "
                "diverge from the formally verified specification. SHALL be "
                "treated as canonical and audited at every release.\n")
    rfc_doc += ("Every lemma is proven. Every theorem is rigorous. The proof "
                "obligations are enumerated formally. The invariants are well-typed "
                "and the morphisms are sound. The endofunctor is canonical. "
                "Soundness and completeness follow from the axiomatic foundation.\n")
    _write(root / "README.md", rfc_doc)
    # Code: a single trivial file, no tests.
    _write(root / "main.py", "x = 1\n")


# --- Prose scoring -------------------------------------------------------

class TestScoreProse:
    def test_no_docs_zero_score(self, tmp_path):
        score = score_prose(tmp_path)
        assert score.total_words == 0
        assert score.score == 0.0

    def test_modest_doc_low_score(self, tmp_path):
        _make_modest_repo(tmp_path)
        score = score_prose(tmp_path)
        assert score.total_words > 0
        # Modest README has no formal vocab, no RFC cadence, no citations.
        assert score.formal_vocab_hits == 0
        assert score.rfc_cadence_hits == 0
        assert score.citation_hits == 0
        assert score.score < 0.3

    def test_theatre_doc_high_score(self, tmp_path):
        _make_theatre_repo(tmp_path)
        score = score_prose(tmp_path)
        assert score.formal_vocab_hits >= 5
        assert score.rfc_cadence_hits >= 3
        assert score.citation_hits >= 5
        assert score.score >= 0.4

    def test_doc_file_list_populated(self, tmp_path):
        _write(tmp_path / "README.md", "# X")
        _write(tmp_path / "ARCHITECTURE.md", "# arch")
        score = score_prose(tmp_path)
        assert "README.md" in score.doc_files
        assert "ARCHITECTURE.md" in score.doc_files


# --- Code scoring --------------------------------------------------------

class TestScoreCode:
    def test_unknown_language_zero_files(self, tmp_path):
        score = score_code(tmp_path)
        assert score.language == "unknown"
        assert score.code_files == 0

    def test_python_detected(self, tmp_path):
        _make_modest_repo(tmp_path)
        score = score_code(tmp_path)
        assert score.language == "python"
        assert score.code_files >= 1
        assert score.test_files >= 1

    def test_test_path_classified(self, tmp_path):
        _write(tmp_path / "src/foo.py", "x=1\n")
        _write(tmp_path / "tests/test_foo.py", "x=1\n")
        score = score_code(tmp_path)
        assert score.code_files == 1
        assert score.test_files == 1

    def test_test_filename_classified(self, tmp_path):
        # No tests/ dir, but file named test_foo.py.
        _write(tmp_path / "test_alone.py", "x=1\n")
        _write(tmp_path / "real_code.py", "x=1\n")
        score = score_code(tmp_path)
        assert score.test_files == 1
        assert score.code_files == 1

    def test_runner_config_detected(self, tmp_path):
        _make_modest_repo(tmp_path)
        score = score_code(tmp_path)
        assert score.has_test_runner_config

    def test_skips_vendored_dirs(self, tmp_path):
        _write(tmp_path / "node_modules/lib/x.py", "junk=1\n")
        _write(tmp_path / "real.py", "x=1\n")
        score = score_code(tmp_path)
        assert score.code_files == 1


# --- End-to-end audit ----------------------------------------------------

class TestAuditRepo:
    def test_modest_repo_not_flagged(self, tmp_path):
        _make_modest_repo(tmp_path)
        report = audit_repo(str(tmp_path))
        assert isinstance(report, AuditReport)
        assert not report.flagged, (
            f"modest repo falsely flagged: ratio={report.mismatch_ratio:.2f}"
        )

    def test_theatre_repo_flagged(self, tmp_path):
        _make_theatre_repo(tmp_path)
        report = audit_repo(str(tmp_path))
        assert report.flagged, (
            f"theatre repo NOT flagged: prose={report.prose.score:.3f}, "
            f"code={report.code.score:.3f}, ratio={report.mismatch_ratio:.2f}"
        )
        assert report.mismatch_ratio > MISMATCH_THRESHOLD

    def test_report_serializable_to_json(self, tmp_path):
        import json
        _make_modest_repo(tmp_path)
        report = audit_repo(str(tmp_path))
        # Round-trip — fails if any non-serializable field sneaks in.
        payload = json.dumps(report.to_dict())
        decoded = json.loads(payload)
        assert "mismatch_ratio" in decoded
        assert "prose" in decoded and "code" in decoded

    def test_threshold_override(self, tmp_path):
        _make_modest_repo(tmp_path)
        report = audit_repo(str(tmp_path), threshold=0.0)
        assert report.flagged  # any nonzero ratio > 0


# --- Score component invariants ------------------------------------------

class TestScoreInvariants:
    def test_prose_score_in_unit_range(self, tmp_path):
        _make_theatre_repo(tmp_path)
        score = score_prose(tmp_path)
        assert 0.0 <= score.score <= 1.0

    def test_code_score_in_unit_range_with_no_tests(self, tmp_path):
        _write(tmp_path / "x.py", "x=1\n")
        score = score_code(tmp_path)
        assert 0.0 <= score.score <= 1.0

    def test_code_score_in_unit_range_with_tests(self, tmp_path):
        _make_modest_repo(tmp_path)
        score = score_code(tmp_path)
        assert 0.0 <= score.score <= 1.0

    def test_empty_score_does_not_divide_by_zero(self):
        prose = ProseScore()
        code = CodeScore()
        assert prose.score == 0.0
        assert code.score == 0.0
