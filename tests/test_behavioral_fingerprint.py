"""Tests for behavioral_fingerprint."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from behavioral_fingerprint import (  # noqa: E402
    COLD_START_THRESHOLD,
    SessionFingerprint,
    analyze_event_log,
    compute_baseline,
    compute_deviation,
    fingerprint_sessions,
    load_events,
)


# --- Fingerprinting -------------------------------------------------------

class TestFingerprinting:
    def test_user_prompt_counted(self):
        events = [
            {"type": "user_prompt", "session_id": "s1", "ts": "1",
             "prompt_length": 100, "project": "p1"},
            {"type": "user_prompt", "session_id": "s1", "ts": "2",
             "prompt_length": 200, "project": "p1"},
        ]
        fps = fingerprint_sessions(events)
        assert "s1" in fps
        assert fps["s1"].prompt_count == 2
        assert fps["s1"].total_prompt_chars == 300

    def test_avg_prompt_length(self):
        events = [
            {"type": "user_prompt", "session_id": "s1", "ts": "1",
             "prompt_length": 100, "project": "p1"},
            {"type": "user_prompt", "session_id": "s1", "ts": "2",
             "prompt_length": 200, "project": "p1"},
        ]
        fp = fingerprint_sessions(events)["s1"]
        assert fp.avg_prompt_length == 150.0

    def test_cv_zero_when_uniform(self):
        events = [
            {"type": "user_prompt", "session_id": "s1", "ts": str(i),
             "prompt_length": 100, "project": "p1"}
            for i in range(5)
        ]
        fp = fingerprint_sessions(events)["s1"]
        assert fp.prompt_length_cv == 0.0

    def test_cv_positive_when_varied(self):
        events = [
            {"type": "user_prompt", "session_id": "s1", "ts": str(i),
             "prompt_length": L, "project": "p1"}
            for i, L in enumerate([10, 100, 1000])
        ]
        fp = fingerprint_sessions(events)["s1"]
        assert fp.prompt_length_cv > 0

    def test_correction_rate(self):
        events = [
            {"type": "user_prompt", "session_id": "s1", "ts": "0",
             "prompt_length": 50, "project": "p1"},
            {"type": "scoring", "ts": "1", "user_correction": True, "project": "p1"},
            {"type": "scoring", "ts": "2", "user_correction": False, "project": "p1"},
            {"type": "scoring", "ts": "3", "user_correction": True, "project": "p1"},
        ]
        fp = fingerprint_sessions(events)["s1"]
        assert fp.scoring_event_count == 3
        assert fp.correction_count == 2
        assert fp.correction_rate == 2 / 3

    def test_read_storm_attribution(self):
        # read_storm_warning has project but no session_id; should be
        # attributed to the project's current session.
        events = [
            {"type": "user_prompt", "session_id": "s1", "ts": "0",
             "prompt_length": 50, "project": "p1"},
            {"type": "read_storm_warning", "ts": "1",
             "project": "p1", "read_count": 7},
        ]
        fp = fingerprint_sessions(events)["s1"]
        assert fp.read_storm_count == 7

    def test_event_without_session_or_project_skipped(self):
        # An event with neither session_id nor project must not create a session.
        events = [{"type": "garbage", "ts": "0"}]
        fps = fingerprint_sessions(events)
        assert fps == {}

    def test_session_defining_event_without_session_id_skipped(self):
        # user_prompt without session_id can't be attributed — don't crash.
        events = [{"type": "user_prompt", "ts": "0", "prompt_length": 50}]
        fps = fingerprint_sessions(events)
        assert fps == {}

    def test_multiple_sessions_separated(self):
        events = [
            {"type": "user_prompt", "session_id": "s1", "ts": "1",
             "prompt_length": 50, "project": "p1"},
            {"type": "user_prompt", "session_id": "s2", "ts": "2",
             "prompt_length": 200, "project": "p2"},
        ]
        fps = fingerprint_sessions(events)
        assert set(fps.keys()) == {"s1", "s2"}
        assert fps["s1"].prompt_count == 1
        assert fps["s2"].prompt_count == 1


# --- Baseline -------------------------------------------------------------

class TestBaseline:
    def _make_fp(self, sid: str, length: int) -> SessionFingerprint:
        fp = SessionFingerprint(session_id=sid)
        fp.prompt_count = 1
        fp.total_prompt_chars = length
        fp.prompt_lengths = [length]
        return fp

    def test_returns_empty_for_one_session(self):
        baseline = compute_baseline([self._make_fp("s1", 100)])
        assert baseline == {}

    def test_uniform_population_zero_stdev(self):
        fps = [self._make_fp(f"s{i}", 100) for i in range(5)]
        baseline = compute_baseline(fps)
        # Mean is 100, stdev is 0
        mean, stdev = baseline["avg_prompt_length"]
        assert mean == 100
        assert stdev == 0

    def test_window_truncation(self):
        # 70 sessions of length 100, then 1 of length 1000.
        # With window=60, the 1000-length one stays in (it's the last 60).
        fps = ([self._make_fp(f"s{i}", 100) for i in range(60)]
               + [self._make_fp("spike", 1000)])
        baseline = compute_baseline(fps, window=60)
        mean, _ = baseline["avg_prompt_length"]
        # 59 of 100 + 1 of 1000 → mean ~115
        assert mean > 100 and mean < 200


# --- Deviation ------------------------------------------------------------

class TestDeviation:
    def test_no_baseline_no_flags(self):
        target = SessionFingerprint(session_id="s1", prompt_count=10)
        report = compute_deviation(target, baseline={}, cold_start=True)
        assert report.flagged_features == []
        assert not report.has_deviation

    def test_cold_start_suppresses_has_deviation(self):
        target = SessionFingerprint(session_id="s1", prompt_count=10)
        baseline = {"prompt_count": (1.0, 0.5)}
        report = compute_deviation(target, baseline, cold_start=True)
        # Z-score of (10-1)/0.5 = 18 — would flag, but cold_start blocks.
        assert "prompt_count" in report.flagged_features
        assert not report.has_deviation  # cold_start gate

    def test_z_score_threshold(self):
        target = SessionFingerprint(session_id="s1", prompt_count=10)
        # mean=5, stdev=1 → z=5 → flagged
        baseline = {"prompt_count": (5.0, 1.0)}
        report = compute_deviation(target, baseline, sigma=2.0)
        assert "prompt_count" in report.flagged_features
        assert report.zscores["prompt_count"] == 5.0

    def test_z_score_below_threshold(self):
        target = SessionFingerprint(session_id="s1", prompt_count=6)
        baseline = {"prompt_count": (5.0, 1.0)}  # z = 1
        report = compute_deviation(target, baseline, sigma=2.0)
        assert "prompt_count" not in report.flagged_features

    def test_zero_stdev_does_not_divide_by_zero(self):
        target = SessionFingerprint(session_id="s1", prompt_count=10)
        baseline = {"prompt_count": (5.0, 0.0)}  # stdev=0
        report = compute_deviation(target, baseline)
        assert report.zscores["prompt_count"] == 0.0
        assert "prompt_count" not in report.flagged_features


# --- Cold-start integration ----------------------------------------------

class TestColdStart:
    def test_threshold_is_30(self):
        # Documented constant — surface it as a real test so future drift breaks here.
        assert COLD_START_THRESHOLD == 30


# --- File-driven end-to-end ----------------------------------------------

class TestEndToEnd:
    def test_missing_log_returns_none(self, tmp_path):
        result = analyze_event_log(tmp_path / "does_not_exist.jsonl")
        assert result is None

    def test_empty_log_returns_none(self, tmp_path):
        log = tmp_path / "log.jsonl"
        log.write_text("")
        result = analyze_event_log(log)
        assert result is None

    def test_load_events_skips_invalid_json(self, tmp_path):
        log = tmp_path / "log.jsonl"
        log.write_text(
            '{"type":"user_prompt","session_id":"s1","ts":"1","prompt_length":50}\n'
            'not-valid-json\n'
            '{"type":"user_prompt","session_id":"s1","ts":"2","prompt_length":75}\n'
        )
        events = load_events(log)
        assert len(events) == 2

    def test_synthetic_log_produces_report(self, tmp_path):
        log = tmp_path / "log.jsonl"
        records: list[dict] = []
        # 35 baseline sessions — vary prompt count from 1..5 so stdev > 0
        # (Z-score is undefined for zero-stdev baselines; we test the
        # working-case here, the zero-stdev no-divide case is unit-tested.)
        ts_counter = 0
        for i in range(35):
            n_prompts = (i % 5) + 1  # 1..5
            for k in range(n_prompts):
                ts_counter += 1
                records.append({
                    "type": "user_prompt", "ts": f"{ts_counter:08d}",
                    "session_id": f"baseline_{i}", "project": f"p{i}",
                    "prompt_length": 100, "turn": k,
                })
        # Target session — 100 prompts, dramatically more than baseline mean of ~3.
        for j in range(100):
            ts_counter += 1
            records.append({
                "type": "user_prompt", "ts": f"{ts_counter:08d}",
                "session_id": "target", "project": "ptgt",
                "prompt_length": 100, "turn": j,
            })
        log.write_text("\n".join(json.dumps(r) for r in records))
        report = analyze_event_log(log, target_session="target")
        assert report is not None
        assert report.cold_start is False  # 36 sessions > threshold of 30
        # prompt_count for target is 100; baseline mean ~3, stdev ~1.4 → z ~ 70
        assert "prompt_count" in report.flagged_features
        assert report.has_deviation


# --- Telemetry dict shape --------------------------------------------------

class TestTelemetryDict:
    def test_has_required_keys(self):
        target = SessionFingerprint(session_id="s1")
        report = compute_deviation(target, baseline={}, cold_start=True)
        d = report.telemetry_dict()
        for key in (
            "session_id", "cold_start", "baseline_size",
            "features", "zscores", "flagged_features", "has_deviation",
        ):
            assert key in d

    def test_serializable_to_json(self):
        target = SessionFingerprint(session_id="s1")
        report = compute_deviation(target, baseline={}, cold_start=True)
        # Will raise TypeError if anything's non-serializable.
        json.dumps(report.telemetry_dict())
