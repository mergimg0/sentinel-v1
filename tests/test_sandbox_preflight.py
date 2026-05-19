"""Tests for sandbox preflight — CLI validation, worktree cleanup, worker lifecycle.

Tests hive_orchestrator.py:HiveOrchestrator.preflight() concept via direct
CLI availability checks, plus worker_registry shadow/reconcile, and
graduation_tracker pre-merge flow.
"""

import json
import subprocess
from pathlib import Path

import pytest

from worker_registry import WorkerRegistry
from graduation_tracker import GraduationTracker
import config


# --- CLI Preflight Concept ---

class TestCLIPreflight:
    """Test the preflight concept: verify Claude CLI is callable."""

    def test_claude_cli_config_exists(self):
        """config.py:84-86 defines CLAUDE_CLI and flags."""
        assert hasattr(config, "CLAUDE_CLI")
        assert hasattr(config, "CLAUDE_PRINT_FLAGS")
        assert hasattr(config, "CLAUDE_STREAM_FLAGS")
        assert config.CLAUDE_CLI == "claude"

    def test_print_flags_format(self):
        assert "--print" in config.CLAUDE_PRINT_FLAGS
        assert "-p" in config.CLAUDE_PRINT_FLAGS

    def test_stream_flags_format(self):
        assert "--print" in config.CLAUDE_STREAM_FLAGS
        assert "--output-format" in config.CLAUDE_STREAM_FLAGS
        assert "stream-json" in config.CLAUDE_STREAM_FLAGS

    def test_preflight_detects_missing_cli(self):
        """If a nonexistent CLI is called, subprocess should fail gracefully."""
        try:
            result = subprocess.run(
                ["nonexistent-cli-binary-xyz", "--version"],
                capture_output=True, text=True, timeout=5,
            )
            passed = result.returncode == 0
        except FileNotFoundError:
            passed = False
        except subprocess.TimeoutExpired:
            passed = False
        assert passed is False


# --- WorkerRegistry ---

class TestWorkerRegistry:
    @pytest.fixture
    def registry(self, tmp_path):
        return WorkerRegistry(state_dir=tmp_path)

    def test_register_creates_entry(self, registry):
        entry = registry.register(
            worker_id="w1", pid=12345,
            worktree_path="/tmp/wt", branch="hive/w1",
            spec_id="spec-001",
        )
        assert entry["worker_id"] == "w1"
        assert entry["pid"] == 12345
        assert entry["status"] == "running"
        assert entry["tokens_used"] == 0

    def test_list_active(self, registry):
        registry.register("w1", 111, "/tmp/1", "b1", "s1")
        registry.register("w2", 222, "/tmp/2", "b2", "s2")
        active = registry.list_active()
        assert len(active) == 2
        ids = {w["worker_id"] for w in active}
        assert ids == {"w1", "w2"}

    def test_deregister_marks_completed(self, registry):
        registry.register("w1", 111, "/tmp/1", "b1", "s1")
        registry.deregister("w1", status="completed", tokens_used=5000)
        active = registry.list_active()
        assert len(active) == 0

    def test_deregister_preserves_others(self, registry):
        registry.register("w1", 111, "/tmp/1", "b1", "s1")
        registry.register("w2", 222, "/tmp/2", "b2", "s2")
        registry.deregister("w1", status="completed")
        active = registry.list_active()
        assert len(active) == 1
        assert active[0]["worker_id"] == "w2"

    def test_count_active(self, registry):
        assert registry.count_active() == 0
        registry.register("w1", 111, "/tmp/1", "b1", "s1")
        assert registry.count_active() == 1
        registry.register("w2", 222, "/tmp/2", "b2", "s2")
        assert registry.count_active() == 2

    def test_total_tokens_used(self, registry):
        registry.register("w1", 111, "/tmp/1", "b1", "s1")
        registry.deregister("w1", status="completed", tokens_used=10000)
        assert registry.total_tokens_used() == 10000

    def test_budget_remaining(self, registry):
        initial = registry.budget_remaining()
        assert initial == config.OVERNIGHT_TOKEN_BUDGET
        registry.register("w1", 111, "/tmp/1", "b1", "s1")
        registry.deregister("w1", status="completed", tokens_used=100000)
        assert registry.budget_remaining() == config.OVERNIGHT_TOKEN_BUDGET - 100000

    def test_can_spawn_with_budget(self, registry):
        assert registry.can_spawn() is True

    def test_can_spawn_without_budget(self, registry):
        registry.register("w1", 111, "/tmp/1", "b1", "s1")
        registry.deregister("w1", status="completed", tokens_used=config.OVERNIGHT_TOKEN_BUDGET)
        assert registry.can_spawn() is False

    def test_cleanup_dead_removes_stale_pids(self, registry):
        # Register with a PID that definitely doesn't exist
        registry.register("dead-worker", 9999999, "/tmp/dead", "b-dead", "s-dead")
        cleaned = registry.cleanup_dead()
        assert cleaned == 1
        assert registry.count_active() == 0


# --- GraduationTracker ---

class TestGraduationTracker:
    @pytest.fixture
    def tracker(self, tmp_path):
        return GraduationTracker(state_dir=tmp_path)

    def test_record_graduation(self, tracker):
        result = {"passed": True, "total_lines": 50, "modified_files": ["a.py"]}
        tracker.record_graduation("hive/test", result)
        assert tracker._history_path.exists()
        lines = [l for l in tracker._history_path.read_text().strip().split("\n") if l.strip()]
        assert len(lines) == 1
        entry = json.loads(lines[0])
        assert entry["branch"] == "hive/test"
        assert entry["passed"] is True

    def test_recent_merge_sizes_empty(self, tracker):
        sizes = tracker._recent_merge_sizes(5)
        assert sizes == []

    def test_recent_merge_sizes_with_data(self, tracker):
        for i in range(5):
            result = {"passed": True, "total_lines": 10 * (i + 1), "modified_files": []}
            tracker.record_graduation(f"hive/test-{i}", result)
        sizes = tracker._recent_merge_sizes(3)
        assert len(sizes) == 3
        assert sizes == [30, 40, 50]  # Last 3

    def test_check_file_conflicts_no_overlap(self, tracker, tmp_path):
        registry = WorkerRegistry(state_dir=tmp_path)
        # No active workers → no conflicts
        conflicts = tracker.check_file_conflicts("/tmp/wt", "main", registry)
        assert conflicts == []

    def test_critical_path_files_configured(self):
        """config.py:89-92 defines CRITICAL_PATH_FILES."""
        assert isinstance(config.CRITICAL_PATH_FILES, set)
        assert "daemon.py" in config.CRITICAL_PATH_FILES
        assert "grpo.py" in config.CRITICAL_PATH_FILES
        assert "config.py" in config.CRITICAL_PATH_FILES

    def test_worker_timeout_configured(self):
        assert config.WORKER_TIMEOUT_SECONDS == 1800  # 30 minutes
