"""Tests for sandbox event logging — prediction accuracy tracking, backfill.

Validates SandboxEvent structure, SandboxEventLog record/backfill cycle,
and Pearson correlation computation for simulation fidelity.
"""

import json
import math

import pytest

from sandbox_events import SandboxEvent, SandboxEventLog


# --- SandboxEvent Dataclass ---

class TestSandboxEvent:
    def test_defaults(self):
        e = SandboxEvent(event_type="create", sandbox_name="sb1")
        assert e.mode == ""
        assert e.project == ""
        assert e.predicted_delta == 0.0
        assert e.actual_delta is None
        assert e.prediction_error is None
        assert e.duration_ms == 0.0
        assert e.ts == ""

    def test_with_all_fields(self):
        e = SandboxEvent(
            event_type="simulate_grpo", sandbox_name="sb-test",
            mode="arch_sentinel", project="proj-123",
            predicted_delta=0.05, actual_delta=0.03,
            prediction_error=0.02, duration_ms=150.0,
        )
        assert e.event_type == "simulate_grpo"
        assert e.predicted_delta == 0.05
        assert e.actual_delta == 0.03


# --- SandboxEventLog.record() ---

class TestSandboxEventLogRecord:
    @pytest.fixture
    def log(self, tmp_path):
        return SandboxEventLog(state_dir=tmp_path)

    def test_record_creates_file(self, log):
        e = SandboxEvent(event_type="create", sandbox_name="sb1")
        log.record(e)
        assert log.path.exists()

    def test_record_writes_jsonl(self, log):
        e = SandboxEvent(event_type="create", sandbox_name="sb1", mode="arch_sentinel")
        log.record(e)
        lines = [l for l in log.path.read_text().strip().split("\n") if l.strip()]
        assert len(lines) == 1
        entry = json.loads(lines[0])
        assert entry["event_type"] == "create"
        assert entry["sandbox_name"] == "sb1"
        assert entry["mode"] == "arch_sentinel"

    def test_record_sets_timestamp(self, log):
        e = SandboxEvent(event_type="test", sandbox_name="sb1")
        assert e.ts == ""
        log.record(e)
        entry = json.loads(log.path.read_text().strip())
        assert entry["ts"] != ""
        assert "T" in entry["ts"]  # ISO format

    def test_record_appends(self, log):
        for i in range(5):
            log.record(SandboxEvent(event_type=f"ev-{i}", sandbox_name=f"sb-{i}"))
        lines = [l for l in log.path.read_text().strip().split("\n") if l.strip()]
        assert len(lines) == 5

    def test_record_preserves_predicted_delta(self, log):
        e = SandboxEvent(
            event_type="simulate_injection", sandbox_name="sb-pred",
            predicted_delta=0.042,
        )
        log.record(e)
        entry = json.loads(log.path.read_text().strip())
        assert abs(entry["predicted_delta"] - 0.042) < 1e-9

    def test_record_none_actual_delta(self, log):
        e = SandboxEvent(event_type="sim", sandbox_name="sb1")
        log.record(e)
        entry = json.loads(log.path.read_text().strip())
        assert entry["actual_delta"] is None


# --- SandboxEventLog.backfill_actual() ---

class TestSandboxEventLogBackfill:
    @pytest.fixture
    def log_with_events(self, tmp_path):
        log = SandboxEventLog(state_dir=tmp_path)
        log.record(SandboxEvent(
            event_type="simulate_injection", sandbox_name="sb-target",
            predicted_delta=0.05, mode="arch_sentinel",
        ))
        log.record(SandboxEvent(
            event_type="simulate_injection", sandbox_name="sb-other",
            predicted_delta=0.10, mode="prompt_forge",
        ))
        return log

    def test_backfill_updates_correct_entry(self, log_with_events):
        log_with_events.backfill_actual("sb-target", actual_delta=0.03)
        lines = log_with_events.path.read_text().strip().split("\n")
        target = json.loads(lines[0])
        assert target["actual_delta"] == 0.03
        assert abs(target["prediction_error"] - 0.02) < 1e-9  # |0.05 - 0.03|

    def test_backfill_does_not_touch_others(self, log_with_events):
        log_with_events.backfill_actual("sb-target", actual_delta=0.03)
        lines = log_with_events.path.read_text().strip().split("\n")
        other = json.loads(lines[1])
        assert other["actual_delta"] is None

    def test_backfill_nonexistent_sandbox(self, log_with_events):
        # Should not crash, just do nothing
        log_with_events.backfill_actual("nonexistent", actual_delta=0.99)
        lines = log_with_events.path.read_text().strip().split("\n")
        for line in lines:
            entry = json.loads(line)
            assert entry["actual_delta"] is None or entry["sandbox_name"] != "nonexistent"

    def test_backfill_on_empty_log(self, tmp_path):
        log = SandboxEventLog(state_dir=tmp_path)
        # Should not crash
        log.backfill_actual("anything", actual_delta=0.5)


# --- SandboxEventLog.compute_prediction_accuracy() ---

class TestPredictionAccuracy:
    @pytest.fixture
    def log(self, tmp_path):
        return SandboxEventLog(state_dir=tmp_path)

    def test_empty_log_returns_zero(self, log):
        result = log.compute_prediction_accuracy()
        assert result["fidelity"] == 0.0
        assert result["samples"] == 0

    def test_insufficient_samples_returns_zero(self, log):
        for i in range(3):  # Need at least 5
            e = SandboxEvent(
                event_type="sim", sandbox_name=f"sb-{i}",
                predicted_delta=0.05, actual_delta=0.04,
            )
            log.record(e)
            # Manually backfill since record sets actual_delta=None via ts override
        # Force write entries with actual_delta set
        log.path.write_text("")
        for i in range(3):
            log.path.open("a").write(json.dumps({
                "event_type": "sim", "sandbox_name": f"sb-{i}",
                "predicted_delta": 0.05, "actual_delta": 0.04,
                "prediction_error": 0.01, "ts": f"2026-04-0{i+1}",
            }) + "\n")
        result = log.compute_prediction_accuracy()
        assert result["samples"] == 3
        assert result["fidelity"] == 0.0  # Below 5 threshold

    def test_perfect_correlation(self, log):
        """When predicted == actual, fidelity should be 1.0."""
        log.path.parent.mkdir(parents=True, exist_ok=True)
        for i in range(10):
            val = 0.01 * (i + 1)
            log.path.open("a").write(json.dumps({
                "event_type": "sim", "sandbox_name": f"sb-{i}",
                "predicted_delta": val, "actual_delta": val,
                "prediction_error": 0.0, "ts": f"2026-04-{i+1:02d}",
            }) + "\n")
        result = log.compute_prediction_accuracy()
        assert result["samples"] == 10
        assert abs(result["fidelity"] - 1.0) < 1e-6

    def test_anticorrelated_returns_negative(self, log):
        """When predicted goes up but actual goes down, fidelity < 0."""
        log.path.parent.mkdir(parents=True, exist_ok=True)
        for i in range(10):
            log.path.open("a").write(json.dumps({
                "event_type": "sim", "sandbox_name": f"sb-{i}",
                "predicted_delta": 0.01 * (i + 1),
                "actual_delta": 0.10 - 0.01 * i,
                "prediction_error": 0.0, "ts": f"2026-04-{i+1:02d}",
            }) + "\n")
        result = log.compute_prediction_accuracy()
        assert result["fidelity"] < 0

    def test_noisy_positive_correlation(self, log):
        """With noise, fidelity should be positive but <1.0."""
        import random
        random.seed(42)
        log.path.parent.mkdir(parents=True, exist_ok=True)
        for i in range(20):
            base = 0.01 * (i + 1)
            log.path.open("a").write(json.dumps({
                "event_type": "sim", "sandbox_name": f"sb-{i}",
                "predicted_delta": base,
                "actual_delta": base + random.gauss(0, 0.01),
                "prediction_error": 0.0, "ts": f"2026-04-{(i % 28)+1:02d}",
            }) + "\n")
        result = log.compute_prediction_accuracy()
        assert result["samples"] == 20
        assert result["fidelity"] > 0.5  # Should be highly correlated despite noise

    def test_respects_n_limit(self, log):
        """Should only use last N events."""
        log.path.parent.mkdir(parents=True, exist_ok=True)
        for i in range(100):
            val = 0.01 * ((i % 10) + 1)
            log.path.open("a").write(json.dumps({
                "event_type": "sim", "sandbox_name": f"sb-{i}",
                "predicted_delta": val, "actual_delta": val,
                "prediction_error": 0.0, "ts": f"2026-01-01T{i:05d}",
            }) + "\n")
        result = log.compute_prediction_accuracy(n=10)
        assert result["samples"] == 10
