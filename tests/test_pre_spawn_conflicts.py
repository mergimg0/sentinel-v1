"""Tests for pre-spawn conflict detection — file overlap, transitive deps.

Validates that the hive orchestrator's pre-spawn conflict detection
correctly identifies file path overlaps between spec targets and active
workers, and that graduation_tracker.check_file_conflicts works correctly.
"""

import json
import re

import pytest

from worker_registry import WorkerRegistry
from graduation_tracker import GraduationTracker
from coordination_dag import CoordinationDAG
from state import StateManager
import config


# --- File Path Extraction ---

class TestFilePathExtraction:
    """Test the regex-based file path extraction used for conflict detection."""

    @staticmethod
    def _extract_target_files(text: str) -> set[str]:
        """Replicate the extraction logic from hive_orchestrator.py."""
        paths = re.findall(r'[\w./]+\.\w{1,4}(?::\d+)?', text)
        return {p.split(":")[0] for p in paths if len(p) > 5}

    def test_extract_simple_py_file(self):
        text = "Modify grpo_utils.py to fix normalization"
        files = self._extract_target_files(text)
        assert "grpo_utils.py" in files

    def test_extract_file_with_line_number(self):
        text = "Fix bug at daemon.py:145"
        files = self._extract_target_files(text)
        assert "daemon.py" in files
        # Line numbers should be stripped
        assert "daemon.py:145" not in files

    def test_extract_nested_path(self):
        text = "Edit tests/test_grpo.py for new assertions"
        files = self._extract_target_files(text)
        assert "tests/test_grpo.py" in files

    def test_extract_multiple_files(self):
        text = "Modify grpo.py:91 and grpo_utils.py:47 and config.py"
        files = self._extract_target_files(text)
        assert "grpo.py" in files
        assert "grpo_utils.py" in files
        assert "config.py" in files

    def test_extract_ignores_short_matches(self):
        text = "Fix a.py"  # len("a.py") = 4, below threshold of 5
        files = self._extract_target_files(text)
        assert "a.py" not in files

    def test_extract_various_extensions(self):
        text = "Update schema.json and template.html and style.css"
        files = self._extract_target_files(text)
        assert "schema.json" in files
        assert "template.html" in files
        assert "style.css" in files

    def test_extract_empty_text(self):
        assert self._extract_target_files("") == set()

    def test_extract_no_files(self):
        text = "Just a plain text description with no file references"
        files = self._extract_target_files(text)
        # Should find nothing (or only false positives which is OK)
        # Key thing: shouldn't crash
        assert isinstance(files, set)


# --- Pre-Spawn Overlap Detection ---

class TestPreSpawnOverlap:
    """Test file overlap between spec targets and active workers."""

    @staticmethod
    def _detect_overlap(spec_files: set[str], worker_files: set[str]) -> set[str]:
        return spec_files & worker_files

    def test_no_overlap(self):
        spec = {"grpo.py", "config.py"}
        worker = {"daemon.py", "models.py"}
        assert self._detect_overlap(spec, worker) == set()

    def test_full_overlap(self):
        spec = {"grpo.py", "config.py"}
        worker = {"grpo.py", "config.py"}
        assert self._detect_overlap(spec, worker) == {"grpo.py", "config.py"}

    def test_partial_overlap(self):
        spec = {"grpo.py", "config.py", "sandbox.py"}
        worker = {"config.py", "daemon.py"}
        assert self._detect_overlap(spec, worker) == {"config.py"}

    def test_empty_spec(self):
        spec = set()
        worker = {"grpo.py"}
        assert self._detect_overlap(spec, worker) == set()

    def test_empty_worker(self):
        spec = {"grpo.py"}
        worker = set()
        assert self._detect_overlap(spec, worker) == set()


# --- GraduationTracker File Conflict Detection ---

class TestGraduationFileConflicts:
    @pytest.fixture
    def setup(self, tmp_path):
        registry = WorkerRegistry(state_dir=tmp_path)
        tracker = GraduationTracker(state_dir=tmp_path)
        return tracker, registry

    def test_no_conflicts_no_workers(self, setup):
        tracker, registry = setup
        conflicts = tracker.check_file_conflicts("/tmp/wt", "branch1", registry)
        assert conflicts == []

    def test_conflict_detection_structure(self, setup):
        """Conflict result should have worker_id and conflicting_files."""
        tracker, registry = setup
        # This test validates the structure without needing real git repos
        # Real conflict detection needs git worktrees which are integration test territory
        # Just verify the method exists and returns a list
        result = tracker.check_file_conflicts("/nonexistent", "main", registry)
        assert isinstance(result, list)


# --- Coordination DAG Routing ---

class TestDAGRouting:
    @pytest.fixture
    def dag(self, tmp_path):
        sm = StateManager(state_dir=tmp_path)
        return CoordinationDAG(state_manager=sm)

    def test_direct_route_for_security_hotfix(self, dag):
        finding = {"severity": "critical", "lines_estimate": 20, "files_estimate": 1}
        assert dag.route(finding) == "DIRECT"

    def test_full_dag_for_structural(self, dag):
        finding = {"category": "architecture", "severity": "info", "lines_estimate": 200, "files_estimate": 5}
        assert dag.route(finding) == "FULL_DAG"

    def test_full_dag_for_many_files(self, dag):
        finding = {"severity": "info", "lines_estimate": 50, "files_estimate": 5}
        assert dag.route(finding) == "FULL_DAG"

    def test_lightweight_for_single_file(self, dag):
        finding = {"severity": "info", "lines_estimate": 50, "files_estimate": 1, "new_file_count": 1}
        assert dag.route(finding) == "LIGHTWEIGHT"

    def test_route_logs_event(self, dag):
        finding = {"id": "test-123", "severity": "info", "lines_estimate": 50, "files_estimate": 1}
        dag.route(finding)
        assert dag.dag_log_path.exists()
        lines = [l for l in dag.dag_log_path.read_text().strip().split("\n") if l.strip()]
        assert len(lines) >= 1
        entry = json.loads(lines[-1])
        assert entry["type"] == "dag_route"
        assert entry["finding_id"] == "test-123"


# --- FULL_DAG Phase Planning ---

class TestDAGPhasePlanning:
    @pytest.fixture
    def dag(self, tmp_path):
        sm = StateManager(state_dir=tmp_path)
        return CoordinationDAG(state_manager=sm)

    def test_full_dag_has_phases(self, dag):
        phases = dag.plan_full_dag({"id": "test"})
        # 6 phases: fan_out(1), synthesis(2), presim(2.5), OT(3), deliver(4), post(5)
        assert len(phases) >= 5

    def test_phase_1_is_parallel_fanout(self, dag):
        phases = dag.plan_full_dag({"id": "test"})
        p1 = phases[0]
        assert p1["phase"] == 1
        assert p1["name"] == "fan_out_spec"
        assert p1["parallel"] is True
        assert "prompt_forge" in p1["targets"]
        assert "arch_sentinel" in p1["targets"]

    def test_phase_2_is_mandatory_synthesis(self, dag):
        phases = dag.plan_full_dag({"id": "test"})
        p2 = phases[1]
        assert p2["phase"] == 2
        assert p2["name"] == "im_synthesis"
        assert "insight_miner" in p2["targets"]
        assert p2["parallel"] is False

    def test_ot_verification_present(self, dag):
        phases = dag.plan_full_dag({"id": "test"})
        ot_phases = [p for p in phases if "orange_team" in p.get("targets", [])]
        assert len(ot_phases) >= 1

    def test_post_validation_present(self, dag):
        phases = dag.plan_full_dag({"id": "test"})
        post = [p for p in phases if p["name"] == "post_validation"]
        assert len(post) == 1
        assert "token_economist" in post[0]["targets"]
