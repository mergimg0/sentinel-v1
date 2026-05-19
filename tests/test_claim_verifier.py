"""Tests for claim-code verifier (Novelty 4) and speaker model."""

import json
import os
import shutil
import subprocess
import pytest
from pathlib import Path

from claim_code_verifier import extract_code_assertions, verify_claim
from speaker_model import SpeakerAccuracyModel


@pytest.fixture
def home_repo_root():
    """Create a fresh git-able directory UNDER $HOME and clean up after.

    `config.validate_project_path` (config.py) rejects any path that does
    not start with `Path.home().resolve()`. pytest's default `tmp_path`
    lives at `/private/var/folders/...` which fails that check, causing
    `verify_assertion` to short-circuit before exercising the grep
    pathspec. Tests for D1 must use a home-rooted directory so the
    actual code path runs.
    """
    base = Path.home() / ".cache" / "sentinel-test-fixtures"
    base.mkdir(parents=True, exist_ok=True)
    d = base / f"repo-{os.urandom(4).hex()}"
    d.mkdir()
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _make_git_repo(root: Path, files: dict[str, str]) -> str:
    """Initialize a git repo with the given files committed.

    `git grep` only sees tracked files, so the test fixtures must be
    committed to the in-tmpdir repo before verify_assertion can find them.
    """
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=root, check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"], cwd=root, check=True,
    )
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(
        ["git", "commit", "-q", "-m", "init"], cwd=root, check=True,
    )
    return str(root)


class TestAssertionExtraction:
    def test_existence_positive(self):
        assertions = extract_code_assertions("the database has indexes on user_id")
        assert len(assertions) >= 1
        assert assertions[0]["assertion_type"] == "existence_positive"
        assert "database" in assertions[0]["entity"]

    def test_existence_negative(self):
        assertions = extract_code_assertions("the API doesn't have rate limiting")
        assert len(assertions) >= 1
        assert assertions[0]["assertion_type"] == "existence_negative"

    def test_behavior_claim(self):
        assertions = extract_code_assertions("config.py handles environment loading")
        assert len(assertions) >= 1
        assert assertions[0]["assertion_type"] == "behavior_claim"
        assert "config.py" in assertions[0]["entity"]

    def test_technology_claim(self):
        assertions = extract_code_assertions("we use PostgreSQL for the main database")
        assert len(assertions) >= 1
        assert assertions[0]["assertion_type"] == "technology_claim"

    def test_vague_claim_returns_empty(self):
        assertions = extract_code_assertions("things are too slow")
        assert assertions == []

    def test_multiple_assertions(self):
        text = "the auth module has JWT tokens. our API doesn't have logging."
        assertions = extract_code_assertions(text)
        assert len(assertions) >= 2

    def test_search_targets_derived(self):
        assertions = extract_code_assertions("the database has indexes")
        assert len(assertions) >= 1
        assert len(assertions[0]["search_targets"]) > 0


class TestVerifyClaim:
    def test_verify_claim_with_vague_text(self, tmp_path):
        result = verify_claim("things need work", str(tmp_path))
        assert result["assertions_found"] == 0
        assert result["verification_coverage"] == 0.0

    def test_verify_claim_returns_coverage(self, tmp_path):
        result = verify_claim(
            "the database has indexes. we use PostgreSQL.",
            str(tmp_path),
        )
        assert "verification_coverage" in result
        assert 0 <= result["verification_coverage"] <= 1.0
        assert "contradictions" in result

    def test_verify_claim_structure(self, tmp_path):
        result = verify_claim("the config module has settings", str(tmp_path))
        assert "claim_text" in result
        assert "assertions_found" in result
        assert "assertions" in result
        assert "overall_accuracy" in result


class TestD1Hardening:
    """Failing tests for D1 acceptance predicates A1, A3, A4 + R3 regression guard.

    These are authored before the implementation lands per TDD discipline
    (spec §7 step 2). After steps 3-6, all four must pass.
    """

    def test_a1_doc_exclusion_falsifies_test_theater_claim(self, home_repo_root):
        # Spec §5 A1, replay of Appendix A.1. Originally written against
        # the live sentinel repo, but a recent in-tree module
        # (test_theater_analyzer.py shipped before this branch was cut)
        # makes "theater" match in real .py files and inadvertently
        # validates the claim. The test uses a home-rooted fixture
        # repo where the target tokens appear ONLY in doc files; with
        # code_only=True the doc files are excluded and the verifier
        # must produce verified=False with the claim in contradictions.
        proj = _make_git_repo(home_repo_root, {
            "src/main.py": "def main():\n    return 0\n",
            "CLAUDE.md": "The daemon has test theater detection logic.\n",
            ".gitignore": "*.pyc\n# theater\n",
        })
        result = verify_claim(
            "the daemon has test theater detection",
            proj,
            code_only=True,
        )
        assert result["assertions"][0]["verified"] is False
        assert (
            "the daemon has test theater detection"
            in result["contradictions"]
        )

    def test_a3_negative_claim_is_falsifiable(self, home_repo_root):
        # Construct a repo containing a file that DOES import requests.
        # Then claim "the module does not import requests" and expect
        # verified=False because the grep hit contradicts the negative claim.
        proj = _make_git_repo(home_repo_root, {
            "module.py": "import requests\n\ndef get(url): return requests.get(url)\n",
        })
        result = verify_claim(
            "the module does not import requests",
            proj,
        )
        assert result["assertions"][0]["verified"] is False
        assert result["assertions"][0]["assertion_text"] in result["contradictions"]
        assert result["assertions"][0]["confidence"] >= 0.7

    def test_a4_extractor_recognises_validates_verb(self):
        out = extract_code_assertions(
            "the search_preheater validates path authority claims"
        )
        assert len(out) >= 1
        assert out[0]["entity"] == "search_preheater"

    def test_r3_extractor_does_not_match_we_should_validate(self):
        # Regression guard for §6 R3: verb expansion must not match free
        # imperatives. The (?:the|our|this) anchor protects against
        # "we should validate input"; this test must pass before AND after
        # D1.e to confirm the anchor wasn't removed.
        assert extract_code_assertions("we should validate input") == []

    def test_a1_live_repo_canary_with_absent_claim(self):
        # OT-5: belt-and-braces canary against codebase evolution.
        # The original A1 fixture lives in tmp_path so it doesn't depend
        # on what's currently in ~/.claude/sentinel. This canary uses a
        # fabricated claim whose tokens are guaranteed absent today
        # (verified by git grep at test-authoring time). If a future
        # codebase change introduces "bluetooth peripheral pairing"
        # tokens to a code file, this test will FAIL and the failure
        # is the right signal — pick a different absent triple, don't
        # paper over by relaxing the assertion.
        live_repo = str(Path.home() / ".claude" / "sentinel")
        result = verify_claim(
            "the daemon has bluetooth peripheral pairing",
            live_repo,
            code_only=True,
        )
        assert result["assertions"][0]["verified"] is False
        assert (
            "the daemon has bluetooth peripheral pairing"
            in result["contradictions"]
        )


class TestD1QualityScoring:
    """Spec §5 A2 — _score_match must reflect match quality.

    These are unit tests on the helper plus one integration check
    against a home_repo_root fixture so the real verify_assertion path
    exercises the new confidence formula end-to-end.
    """

    def test_a2_score_low_for_doc_only_hits(self):
        from claim_code_verifier import _score_match
        # Only doc files hit, target is uninformative — confidence floors near zero.
        score = _score_match(
            files=[".gitignore", ".tldrignore", "CLAUDE.md"],
            target="test",  # stop word
            match_count=3,
        )
        assert score <= 0.15, f"expected <=0.15, got {score:.3f}"

    def test_a2_score_high_for_multi_py_hits(self):
        from claim_code_verifier import _score_match
        # 3+ .py files, 6+ char target — strong signal.
        score = _score_match(
            files=["a.py", "b.py", "c.py", "d.py"],
            target="preheater",
            match_count=4,
        )
        assert score >= 0.5, f"expected >=0.5, got {score:.3f}"

    def test_a2_score_capped_at_0_7(self):
        from claim_code_verifier import _score_match
        score = _score_match(
            files=["a.py"] * 10,
            target="cryptographic_signature",
            match_count=10,
        )
        assert score <= 0.7

    def test_a2_score_dotfile_dominated(self):
        from claim_code_verifier import _score_match
        score = _score_match(
            files=[".env", ".gitignore"],
            target="key",  # short token
            match_count=2,
        )
        # short token + dotfile-only → very low confidence.
        assert score <= 0.1

    def test_a2_integration_low_score_for_doc_dominated(self, home_repo_root):
        # Build a repo where the only tracked file is a .md.  Disable
        # code_only so the doc gets searched, then assert the verifier
        # ends up with a low confidence (doc-only file-type weight 0.2,
        # 4-char target, single match).
        proj = _make_git_repo(home_repo_root, {
            "DESIGN.md": "The pipeline supports streaming ingestion.\n",
        })
        result = verify_claim(
            "the pipeline supports streaming",
            proj,
            code_only=False,
        )
        if result["assertions"]:
            assert result["assertions"][0]["confidence"] <= 0.2

    def test_a2_integration_high_score_for_py_match(self, home_repo_root):
        # Build a repo with the target in a real .py file.
        proj = _make_git_repo(home_repo_root, {
            "src/auth.py": (
                "class TokenAuthenticator:\n"
                "    def validate_token(self, token):\n"
                "        return token\n"
            ),
        })
        result = verify_claim(
            "the auth module validates token",
            proj,
        )
        # _score_match: 1.0 type * 1.0 spec * (0.5+0.5*1/5) → 0.42 (one .py hit)
        assert result["assertions"][0]["verified"] is True
        assert result["assertions"][0]["confidence"] >= 0.4


class TestSpeakerAccuracyModel:
    @pytest.fixture
    def state_dir(self, tmp_path):
        d = tmp_path / "state"
        d.mkdir()
        return d

    @pytest.fixture
    def model(self, state_dir):
        return SpeakerAccuracyModel(state_dir)

    def test_record_verification(self, model):
        model.record_verification("speaker-1", True, 0.9)
        profile = model.get_speaker_profile("speaker-1")
        assert profile["total_claims"] == 1
        assert profile["verified_count"] == 1
        assert profile["accuracy_rate"] == 1.0

    def test_accuracy_rate_updates(self, model):
        model.record_verification("speaker-1", True, 0.9)
        model.record_verification("speaker-1", False, 0.8)
        model.record_verification("speaker-1", True, 0.85)
        profile = model.get_speaker_profile("speaker-1")
        assert profile["total_claims"] == 3
        assert profile["verified_count"] == 2
        assert abs(profile["accuracy_rate"] - 0.6667) < 0.01

    def test_get_all_profiles_sorted(self, model):
        model.record_verification("speaker-1", True, 0.9)
        model.record_verification("speaker-2", False, 0.8)
        model.record_verification("speaker-2", True, 0.8)
        profiles = model.get_all_profiles()
        assert len(profiles) == 2
        assert profiles[0]["speaker_id"] == "speaker-1"  # 100% accuracy first

    def test_empty_speaker_id_ignored(self, model):
        model.record_verification("", True, 0.9)
        assert model.get_all_profiles() == []

    def test_engagement_tracking(self, model):
        model.record_engagement("speaker-1", "claim", "standup-1")
        model.record_engagement("speaker-1", "claim", "standup-2")
        model.record_engagement("speaker-1", "seed", "standup-2")
        engagement = model.get_engagement("speaker-1")
        assert engagement["total_events"] == 3
        assert engagement["claim_rate"] == pytest.approx(2 / 3, abs=0.01)
        assert engagement["seed_contribution"] == pytest.approx(1 / 3, abs=0.01)

    def test_accuracy_history_capped(self, model):
        for i in range(30):
            model.record_verification("speaker-1", i % 2 == 0, 0.8)
        profile = model.get_speaker_profile("speaker-1")
        assert len(profile["accuracy_history"]) <= 20


class TestSeedCascade:
    """Test seed cascade routing in forgestream_event_handlers."""

    def test_cascade_targets(self):
        from forgestream_event_handlers import handle_seed
        # Verify the function exists and has the cascade logic
        import inspect
        source = inspect.getsource(handle_seed)
        assert "cascade_id" in source
        assert "CascadeTarget" in source
        assert "idea_reactor" in source
        assert "orange_team" in source
        assert "arch_sentinel" in source

    def test_cascade_log_created(self, tmp_path):
        """Verify cascade log uses append_capped (OT SC1)."""
        from forgestream_event_handlers import handle_seed
        from models import SentinelEvent
        from unittest.mock import MagicMock

        state = MagicMock()
        state.state_dir = tmp_path

        event = SentinelEvent(
            event_id="test-seed-001",
            payload={
                "forgestream_type": "seed",
                "description": "Consider caching user profiles",
            },
        )
        handle_seed(state, event)

        # Should have created cascade log
        cascade_log = tmp_path / "seed_cascades.jsonl"
        assert cascade_log.exists()
        entry = json.loads(cascade_log.read_text().splitlines()[0])
        assert entry["type"] == "cascade_initiated"
        assert "cascade-seed-" in entry["cascade_id"]
