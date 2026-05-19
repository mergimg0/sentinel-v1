"""Tests for the Thinking Length Tripwire — real-time cognitive load measurement."""

import json
import pytest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from thinking_tripwire import ThinkingTripwire, on_thinking_capture, drain_for_pre_tool


@pytest.fixture
def tw(tmp_path):
    return ThinkingTripwire(tmp_path)


def test_below_threshold_no_trigger(tw):
    """Blocks under 3K chars should not trigger."""
    result = tw.evaluate_block(2000, turn=1, session_id="s1")
    assert result is None


def test_extended_threshold(tw):
    """Blocks 3K-5K chars trigger 'extended' severity."""
    result = tw.evaluate_block(4000, turn=1, session_id="s1")
    assert result == "extended"


def test_struggling_threshold(tw):
    """Blocks 5K-10K chars trigger 'struggling' severity."""
    result = tw.evaluate_block(7000, turn=1, session_id="s1")
    assert result == "struggling"


def test_critical_threshold(tw):
    """Blocks >10K chars trigger 'critical' severity."""
    result = tw.evaluate_block(15000, turn=1, session_id="s1")
    assert result == "critical"


def test_cooldown(tw):
    """Tripwire should respect cooldown between triggers."""
    tw.evaluate_block(15000, turn=1, session_id="s1")
    result = tw.evaluate_block(15000, turn=2, session_id="s1")
    assert result == "critical"  # Still returns severity
    # But queue shouldn't grow unbounded
    queue = tw._read_queue()
    assert len(queue) <= 2


def test_drain_queue(tw):
    """Drain should return the most severe queued intervention."""
    tw.evaluate_block(4000, turn=1, session_id="s1")
    tw.evaluate_block(15000, turn=5, session_id="s1")
    msg = tw.drain_queue(current_turn=6)
    assert msg is not None
    assert "TRIPWIRE" in msg


def test_drain_empty_queue(tw):
    """Drain on empty queue returns None."""
    msg = tw.drain_queue(current_turn=1)
    assert msg is None


def test_drain_removes_entry(tw):
    """After drain, queue should be shorter."""
    tw.evaluate_block(15000, turn=1, session_id="s1")
    assert len(tw._read_queue()) == 1
    tw.drain_queue(current_turn=2)
    assert len(tw._read_queue()) == 0


def test_history_appended(tw):
    """Each trigger should append to history file."""
    tw.evaluate_block(5000, turn=1, session_id="s1")
    tw.evaluate_block(10000, turn=5, session_id="s1")
    assert tw._history_path.exists()
    lines = tw._history_path.read_text().strip().split("\n")
    assert len(lines) == 2


def test_stats(tw):
    """Stats should report queue and history counts."""
    tw.evaluate_block(15000, turn=1, session_id="s1")
    stats = tw.stats()
    assert stats["queued"] == 1
    assert stats["total_triggered"] == 1


def test_module_api(tmp_path):
    """Module-level on_thinking_capture + drain_for_pre_tool round trip."""
    severity = on_thinking_capture(tmp_path, block_length=12000, turn=5, session_id="s1")
    assert severity == "critical"
    msg = drain_for_pre_tool(tmp_path, current_turn=6)
    assert msg is not None
    assert "[TRIPWIRE]" in msg


def test_max_queued(tw):
    """Queue should not exceed MAX_QUEUED entries."""
    tw.evaluate_block(15000, turn=1, session_id="s1")
    tw.evaluate_block(15000, turn=5, session_id="s1")
    tw.evaluate_block(15000, turn=9, session_id="s1")
    queue = tw._read_queue()
    assert len(queue) <= 2


def test_critical_message_content(tw):
    """Critical message should contain actionable advice."""
    tw.evaluate_block(15000, turn=1, session_id="s1")
    msg = tw.drain_queue(current_turn=2)
    assert "sub-problems" in msg
    assert "15,000" in msg
