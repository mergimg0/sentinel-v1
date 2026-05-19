"""Tests for extraction.py — Insight Miner daemon-side heuristics."""

import pytest
from extraction import (
    detect_hot_path,
    detect_session_continuity,
    detect_commit_checkpoint,
    run_all,
)


def _post_tool(file: str, tool: str = "Read") -> dict:
    return {"event_type": "post_tool", "payload": {"tool_name": tool, "file": file}}


def _pre_tool_bash(command: str) -> dict:
    return {"event_type": "pre_tool", "payload": {"tool_name": "Bash", "tool_input": {"command": command}}}


def _user_prompt(text: str) -> dict:
    return {"event_type": "user_prompt", "payload": {"prompt": text}}


class TestHotPath:
    def test_triggers_at_3(self):
        events = [_post_tool("a.py")] * 3
        result = detect_hot_path(events)
        assert result is not None
        assert result.pattern == "hot_path"
        assert "a.py" in result.injectable_text
        assert "3 times" in result.injectable_text

    def test_no_trigger_at_2(self):
        events = [_post_tool("a.py")] * 2
        assert detect_hot_path(events) is None

    def test_only_last_20(self):
        old = [_post_tool("old.py")] * 5
        recent = [_post_tool("new.py")] * 18
        events = old + recent
        result = detect_hot_path(events)
        assert result is not None
        assert "new.py" in result.injectable_text


class TestSessionContinuity:
    def test_detects_correction_repeat(self):
        events = [
            _user_prompt("no that is wrong fix the auth bug properly"),
            _user_prompt("fix the auth bug properly not the database"),
        ]
        result = detect_session_continuity(events)
        assert result is not None
        assert result.pattern == "session_continuity"

    def test_no_trigger_without_correction(self):
        events = [
            _user_prompt("fix the auth bug"),
            _user_prompt("now add tests for auth"),
        ]
        assert detect_session_continuity(events) is None

    def test_no_trigger_with_different_follow_up(self):
        events = [
            _user_prompt("wrong, revert that change"),
            _user_prompt("completely different topic about databases"),
        ]
        result = detect_session_continuity(events)
        # Low overlap -> no trigger
        assert result is None


class TestCommitCheckpoint:
    def test_triggers_at_5_edits(self):
        events = [_post_tool("handler.py", "Edit")] * 5
        result = detect_commit_checkpoint(events)
        assert result is not None
        assert "5 uncommitted" in result.injectable_text

    def test_no_trigger_at_4(self):
        events = [_post_tool("handler.py", "Edit")] * 4
        assert detect_commit_checkpoint(events) is None

    def test_clears_on_commit(self):
        events = [
            _post_tool("handler.py", "Edit"),
            _post_tool("handler.py", "Edit"),
            _post_tool("handler.py", "Edit"),
            _pre_tool_bash("git commit -m 'checkpoint'"),
            _post_tool("handler.py", "Edit"),
            _post_tool("handler.py", "Edit"),
        ]
        assert detect_commit_checkpoint(events) is None  # only 2 after commit

    def test_uses_pre_tool_not_post_tool_for_commit(self):
        """Ensures we check pre_tool (command text) not post_tool (stdout)."""
        events = [_post_tool("handler.py", "Edit")] * 6
        # Add a post_tool Bash that happens to mention commit in output — should NOT clear
        events.append({"event_type": "post_tool", "payload": {
            "tool_name": "Bash", "file": "", "tool_output_summary": "1 file changed (git commit)"
        }})
        result = detect_commit_checkpoint(events)
        assert result is not None  # post_tool doesn't clear, so 6 edits remain


class TestRunAll:
    def test_returns_multiple(self):
        events = (
            [_post_tool("a.py", "Read")] * 4
            + [_post_tool("b.py", "Edit")] * 6
        )
        results = run_all(events)
        patterns = {r.pattern for r in results}
        assert "hot_path" in patterns
        assert "commit_checkpoint" in patterns
