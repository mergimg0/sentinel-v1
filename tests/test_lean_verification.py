"""Tests for Lean 4 verification — proof obligation extraction, caching, timeout.

Tests ProofObligationExtractor against the OBLIGATION_MAP and LEAN_TEMPLATES,
LeanRunner cache behavior, and graceful handling of missing Lean 4 toolchain.
"""

import json
import hashlib

import pytest

from lean_verification import (
    ObligationType,
    ProofObligation,
    ProofResult,
    ProofObligationExtractor,
    LeanRunner,
    extract_diff_functions,
)
import config


# --- ObligationType Enum ---

class TestObligationType:
    def test_all_values(self):
        assert ObligationType.WEIGHT_INVARIANT == "weight_invariant"
        assert ObligationType.WORKER_ISOLATION == "worker_isolation"
        assert ObligationType.INJECTION_BOUNDS == "injection_bounds"
        assert ObligationType.BUDGET_CONSTRAINT == "budget_constraint"
        assert ObligationType.CONVERGENCE_PREREQ == "convergence_prereq"


# --- ProofObligation Dataclass ---

class TestProofObligation:
    def test_defaults(self):
        po = ProofObligation(
            obligation_id="po-1", obligation_type=ObligationType.WEIGHT_INVARIANT,
            lean_statement="theorem x := sorry", source_file="grpo.py",
            source_function="normalize_weights", diff_size=10,
        )
        assert po.status == "pending"
        assert po.proof_time_ms == 0.0
        assert po.counterexample == ""
        assert po.cached is False


# --- ProofResult Dataclass ---

class TestProofResult:
    def test_defaults(self):
        pr = ProofResult()
        assert pr.obligations == []
        assert pr.all_verified is False
        assert pr.total_time_ms == 0.0
        assert pr.cache_hits == 0


# --- ProofObligationExtractor ---

class TestProofObligationExtractor:
    @pytest.fixture
    def extractor(self):
        return ProofObligationExtractor()

    def test_obligation_map_covers_critical_functions(self, extractor):
        """All 10 mapped functions produce obligations."""
        expected = {
            "normalize_weights", "_check_constraints", "generate_perturbations",
            "register", "check_file_conflicts",
            "queue_injection", "compute_bid",
            "vickrey_allocate",
            "tune", "_get_sigma",
        }
        assert set(extractor.OBLIGATION_MAP.keys()) == expected

    def test_lean_templates_cover_all_types(self, extractor):
        """Every ObligationType has a corresponding Lean template."""
        for ob_type in ObligationType:
            assert ob_type in extractor.LEAN_TEMPLATES, f"Missing template for {ob_type}"

    def test_extract_single_function(self, extractor):
        diff = [{"file": "grpo_utils.py", "functions": ["normalize_weights"], "lines_changed": 5}]
        obligations = extractor.extract(diff)
        assert len(obligations) == 1
        assert obligations[0].obligation_type == ObligationType.WEIGHT_INVARIANT
        assert obligations[0].source_function == "normalize_weights"
        assert obligations[0].source_file == "grpo_utils.py"
        assert obligations[0].diff_size == 5

    def test_extract_multiple_functions_same_file(self, extractor):
        diff = [{
            "file": "grpo.py",
            "functions": ["tune", "_get_sigma", "_check_constraints"],
            "lines_changed": 50,
        }]
        obligations = extractor.extract(diff)
        assert len(obligations) == 3
        types = {ob.obligation_type for ob in obligations}
        assert ObligationType.CONVERGENCE_PREREQ in types
        assert ObligationType.WEIGHT_INVARIANT in types

    def test_extract_unmapped_functions_ignored(self, extractor):
        diff = [{"file": "foo.py", "functions": ["some_random_func", "another_one"], "lines_changed": 20}]
        obligations = extractor.extract(diff)
        assert len(obligations) == 0

    def test_extract_mixed_mapped_and_unmapped(self, extractor):
        diff = [{
            "file": "grpo_utils.py",
            "functions": ["normalize_weights", "some_helper", "generate_perturbations"],
            "lines_changed": 30,
        }]
        obligations = extractor.extract(diff)
        assert len(obligations) == 2  # Only the mapped ones

    def test_extract_multiple_files(self, extractor):
        diff = [
            {"file": "grpo_utils.py", "functions": ["normalize_weights"], "lines_changed": 5},
            {"file": "worker_registry.py", "functions": ["register"], "lines_changed": 10},
            {"file": "vickrey_auction.py", "functions": ["compute_bid", "vickrey_allocate"], "lines_changed": 15},
        ]
        obligations = extractor.extract(diff)
        assert len(obligations) == 4
        types = {ob.obligation_type for ob in obligations}
        assert ObligationType.WEIGHT_INVARIANT in types
        assert ObligationType.WORKER_ISOLATION in types
        assert ObligationType.INJECTION_BOUNDS in types
        assert ObligationType.BUDGET_CONSTRAINT in types

    def test_extract_empty_diff(self, extractor):
        assert extractor.extract([]) == []

    def test_extract_empty_functions(self, extractor):
        diff = [{"file": "grpo.py", "functions": [], "lines_changed": 100}]
        assert extractor.extract(diff) == []

    def test_obligation_ids_are_unique(self, extractor):
        diff = [
            {"file": "grpo.py", "functions": ["tune", "_get_sigma"], "lines_changed": 10},
            {"file": "grpo_utils.py", "functions": ["normalize_weights"], "lines_changed": 5},
        ]
        obligations = extractor.extract(diff)
        ids = [ob.obligation_id for ob in obligations]
        assert len(ids) == len(set(ids)), "Duplicate obligation IDs"

    def test_obligation_id_format(self, extractor):
        diff = [{"file": "grpo_utils.py", "functions": ["normalize_weights"], "lines_changed": 5}]
        obligations = extractor.extract(diff)
        oid = obligations[0].obligation_id
        assert oid.startswith("po-")
        assert "grpo_utils.py" in oid
        assert "normalize_weights" in oid

    def test_lean_statement_contains_weight_floor(self, extractor):
        """Weight invariant template should use config.GRPO_WEIGHT_FLOOR."""
        diff = [{"file": "grpo_utils.py", "functions": ["normalize_weights"], "lines_changed": 5}]
        obligations = extractor.extract(diff)
        lean = obligations[0].lean_statement
        assert str(config.GRPO_WEIGHT_FLOOR) in lean

    def test_diff_proportionality(self, extractor):
        """Small diff → few obligations, large diff → more obligations."""
        small_diff = [{"file": "grpo.py", "functions": ["tune"], "lines_changed": 5}]
        large_diff = [
            {"file": "grpo.py", "functions": ["tune", "_get_sigma"], "lines_changed": 50},
            {"file": "grpo_utils.py", "functions": ["normalize_weights", "generate_perturbations"], "lines_changed": 100},
            {"file": "vickrey_auction.py", "functions": ["compute_bid", "vickrey_allocate"], "lines_changed": 50},
        ]
        small_obs = extractor.extract(small_diff)
        large_obs = extractor.extract(large_diff)
        assert len(large_obs) > len(small_obs)


# --- LeanRunner ---

class TestLeanRunner:
    @pytest.fixture
    def runner(self, tmp_path):
        return LeanRunner(lean_dir=tmp_path / "lean4")

    def test_empty_cache_on_init(self, runner):
        assert runner._cache == {}

    def test_cache_persistence(self, tmp_path):
        runner1 = LeanRunner(lean_dir=tmp_path / "lean4")
        runner1._cache["abc123"] = {"status": "verified", "ts": "2026-04-05"}
        runner1._save_cache()

        runner2 = LeanRunner(lean_dir=tmp_path / "lean4")
        assert "abc123" in runner2._cache
        assert runner2._cache["abc123"]["status"] == "verified"

    def test_prove_with_cache_hit(self, runner):
        # Pre-populate cache
        ob = ProofObligation(
            obligation_id="cached-ob", obligation_type=ObligationType.WEIGHT_INVARIANT,
            lean_statement="theorem x := sorry", source_file="test.py",
            source_function="test", diff_size=5,
        )
        cache_key = hashlib.md5(ob.lean_statement.encode()).hexdigest()
        runner._cache[cache_key] = {"status": "verified", "ts": "2026-04-05"}

        result = runner.prove([ob])
        assert result.cache_hits == 1
        assert result.obligations[0].cached is True
        assert result.obligations[0].status == "verified"
        assert result.obligations[0].proof_time_ms == 0.0

    def test_prove_without_lean_installed(self, runner):
        """When lake is not installed, should fail gracefully."""
        ob = ProofObligation(
            obligation_id="no-lean", obligation_type=ObligationType.INJECTION_BOUNDS,
            lean_statement="theorem y := sorry", source_file="test.py",
            source_function="test", diff_size=5,
        )
        result = runner.prove([ob])
        assert len(result.obligations) == 1
        # Should be "failed" with FileNotFoundError message (lake not installed)
        assert result.obligations[0].status in ("failed", "timeout")
        if result.obligations[0].status == "failed":
            assert "not installed" in result.obligations[0].counterexample or "lake" in result.obligations[0].counterexample.lower() or result.obligations[0].counterexample != ""

    def test_prove_caches_result(self, runner):
        ob = ProofObligation(
            obligation_id="cache-new", obligation_type=ObligationType.WEIGHT_INVARIANT,
            lean_statement="theorem z := sorry", source_file="test.py",
            source_function="test", diff_size=5,
        )
        runner.prove([ob])
        cache_key = hashlib.md5(ob.lean_statement.encode()).hexdigest()
        assert cache_key in runner._cache

    def test_prove_multiple_with_partial_cache(self, runner):
        ob1 = ProofObligation(
            obligation_id="ob1", obligation_type=ObligationType.WEIGHT_INVARIANT,
            lean_statement="theorem a := sorry", source_file="a.py",
            source_function="f", diff_size=1,
        )
        ob2 = ProofObligation(
            obligation_id="ob2", obligation_type=ObligationType.INJECTION_BOUNDS,
            lean_statement="theorem b := sorry", source_file="b.py",
            source_function="g", diff_size=2,
        )
        # Cache ob1 only
        key1 = hashlib.md5(ob1.lean_statement.encode()).hexdigest()
        runner._cache[key1] = {"status": "verified", "ts": "2026-04-05"}

        result = runner.prove([ob1, ob2])
        assert len(result.obligations) == 2
        assert result.cache_hits == 1
        assert result.obligations[0].cached is True
        assert result.obligations[1].cached is False

    def test_all_verified_flag(self, runner):
        """all_verified should be True only if every obligation is 'verified'."""
        ob = ProofObligation(
            obligation_id="v", obligation_type=ObligationType.WEIGHT_INVARIANT,
            lean_statement="theorem v := sorry", source_file="t.py",
            source_function="f", diff_size=1,
        )
        key = hashlib.md5(ob.lean_statement.encode()).hexdigest()
        runner._cache[key] = {"status": "verified", "ts": "now"}

        result = runner.prove([ob])
        assert result.all_verified is True

    def test_all_verified_false_on_failure(self, runner):
        ob = ProofObligation(
            obligation_id="f", obligation_type=ObligationType.WEIGHT_INVARIANT,
            lean_statement="theorem f_new := sorry", source_file="t.py",
            source_function="f", diff_size=1,
        )
        # No cache → will try to run lake → will fail (not installed)
        result = runner.prove([ob])
        assert result.all_verified is False

    def test_is_available_without_lean(self, runner):
        # In CI/test environments, Lean 4 is likely not installed
        available = runner.is_available()
        assert isinstance(available, bool)

    def test_prove_empty_list(self, runner):
        result = runner.prove([])
        assert result.all_verified is True  # vacuously true
        assert result.obligations == []
        assert result.cache_hits == 0
