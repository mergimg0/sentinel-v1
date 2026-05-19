"""Tests for Session Compaction."""

import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from session_compaction import (
    compact_event_queue, CompactionResult, _summarize_events,
    COMPACT_THRESHOLD_EVENTS, COMPACT_PRESERVE_RECENT,
)


def _write_events(path: Path, count: int) -> None:
    """Write N fake events to a JSONL file."""
    with path.open("w") as f:
        for i in range(count):
            event = {
                "event_type": "pre_tool",
                "session_id": f"s{i % 3}",
                "timestamp": f"2026-04-12T{10 + i // 60:02d}:{i % 60:02d}:00Z",
                "payload": {
                    "tool_name": "Read" if i % 2 == 0 else "Grep",
                    "file": f"/src/file_{i % 10}.py" if i % 3 == 0 else "",
                },
            }
            f.write(json.dumps(event) + "\n")


def test_no_compaction_below_threshold(tmp_path):
    events_path = tmp_path / "events.jsonl"
    _write_events(events_path, 100)
    result = compact_event_queue(events_path, "test_mode")
    assert not result.compacted


def test_compaction_above_threshold(tmp_path):
    events_path = tmp_path / "events.jsonl"
    _write_events(events_path, COMPACT_THRESHOLD_EVENTS + 200)
    result = compact_event_queue(events_path, "test_mode")
    assert result.compacted
    assert result.removed_count > 0
    assert result.preserved_count == COMPACT_PRESERVE_RECENT


def test_compaction_preserves_recent(tmp_path):
    events_path = tmp_path / "events.jsonl"
    count = COMPACT_THRESHOLD_EVENTS + 100
    _write_events(events_path, count)
    compact_event_queue(events_path, "test_mode")

    # Read back and check structure
    lines = events_path.read_text().strip().split("\n")
    first = json.loads(lines[0])
    assert first["event_type"] == "compaction_summary"
    # Remaining lines are preserved recent events
    assert len(lines) == COMPACT_PRESERVE_RECENT + 1  # summary + recent


def test_summary_content(tmp_path):
    events_path = tmp_path / "events.jsonl"
    _write_events(events_path, COMPACT_THRESHOLD_EVENTS + 50)
    result = compact_event_queue(events_path, "test_mode")
    assert "[COMPACTION]" in result.summary_text
    assert "test_mode" in result.summary_text


def test_nonexistent_file():
    result = compact_event_queue(Path("/nonexistent/events.jsonl"), "mode")
    assert not result.compacted


def test_summarize_events():
    events = [
        {"event_type": "pre_tool", "timestamp": "2026-04-12T10:00:00Z",
         "session_id": "s1", "payload": {"tool_name": "Read", "file": "a.py"}},
        {"event_type": "post_tool", "timestamp": "2026-04-12T10:01:00Z",
         "session_id": "s1", "payload": {"tool_name": "Grep", "file": "b.py"}},
        {"event_type": "pre_tool", "timestamp": "2026-04-12T10:02:00Z",
         "session_id": "s2", "payload": {"tool_name": "Read", "file": ""}},
    ]
    summary = _summarize_events(events, "insight_miner")
    assert "insight_miner" in summary
    assert "3 events" in summary
    assert "Sessions: 2" in summary


def test_summarize_empty():
    assert _summarize_events([], "mode") == "No events to summarize."


def test_saved_kb_positive(tmp_path):
    events_path = tmp_path / "events.jsonl"
    _write_events(events_path, COMPACT_THRESHOLD_EVENTS + 500)
    result = compact_event_queue(events_path, "test_mode")
    assert result.estimated_saved_kb > 0
