"""Tests for Sentinel state manager."""

import json
import pytest

from state import StateManager
from models import SentinelEvent, Insight, SOSState
import config


@pytest.fixture
def tmp_state(tmp_path):
    return StateManager(state_dir=tmp_path)


class TestSessionSignal:
    def test_write_and_read_signal(self, tmp_state):
        tmp_state.update_signal(
            session_id="abc-123",
            working_dir="/projects/forgestream",
            current_file="trust_region.py",
            turn_count=5,
        )
        signal = tmp_state.read_signal()
        assert signal["active"] is True
        assert signal["session_id"] == "abc-123"
        assert signal["turn_count"] == 5

    def test_signal_file_created(self, tmp_state):
        tmp_state.update_signal(session_id="x", working_dir="/x")
        assert (tmp_state.state_dir / "session_signal.json").exists()


class TestEventRouting:
    def test_route_event_to_all_modes(self, tmp_state):
        event = SentinelEvent(
            event_type="user_prompt",
            session_id="abc-123",
            payload={"prompt": "fix bug"},
        )
        tmp_state.route_event(event)

        for mode in config.MODES:
            events_file = tmp_state.state_dir / "modes" / mode / "events.jsonl"
            assert events_file.exists()
            lines = events_file.read_text().strip().split("\n")
            assert len(lines) == 1
            parsed = json.loads(lines[0])
            assert parsed["event_type"] == "user_prompt"

    def test_route_multiple_events(self, tmp_state):
        for i in range(3):
            event = SentinelEvent(
                event_type="user_prompt",
                session_id="abc-123",
                payload={"prompt": f"prompt {i}"},
            )
            tmp_state.route_event(event)

        events_file = tmp_state.state_dir / "modes" / "prompt_forge" / "events.jsonl"
        lines = events_file.read_text().strip().split("\n")
        assert len(lines) == 3


class TestSessionContext:
    def test_update_context_from_user_prompt(self, tmp_state):
        event = SentinelEvent(
            event_type="user_prompt",
            session_id="abc-123",
            payload={"prompt": "fix the auth bug", "cwd": "/projects/fs"},
        )
        tmp_state.update_context(event)
        ctx = tmp_state.read_context()
        assert len(ctx["recent_prompts"]) == 1
        assert ctx["recent_prompts"][0]["summary"] == "fix the auth bug"

    def test_update_context_from_post_tool(self, tmp_state):
        event = SentinelEvent(
            event_type="post_tool",
            session_id="abc-123",
            payload={"tool_name": "Edit", "file": "auth.py"},
        )
        tmp_state.update_context(event)
        ctx = tmp_state.read_context()
        assert "auth.py" in ctx["files_touched"]

    def test_context_tracks_turn_count(self, tmp_state):
        for i in range(3):
            event = SentinelEvent(
                event_type="user_prompt",
                session_id="abc-123",
                payload={"prompt": f"turn {i}"},
            )
            tmp_state.update_context(event)
        ctx = tmp_state.read_context()
        assert ctx["turn_count"] == 3


class TestInjections:
    def test_write_and_read_injection(self, tmp_state):
        insight = Insight(
            insight_id="ot-001",
            mode="orange_team",
            content="No rate limiting",
            injectable_text="[SENTINEL:ORANGE_TEAM] No rate limiting",
            confidence=0.87,
        )
        tmp_state.queue_injection(insight)
        pending = tmp_state.read_pending_injections()
        assert len(pending) == 1
        assert pending[0]["injectable_text"] == "[SENTINEL:ORANGE_TEAM] No rate limiting"

    def test_clear_pending_injections(self, tmp_state):
        insight = Insight(
            insight_id="pf-001",
            mode="prompt_forge",
            injectable_text="[SENTINEL:PROMPT_FORGE] Add specifics",
            confidence=0.92,
        )
        tmp_state.queue_injection(insight)
        assert len(tmp_state.read_pending_injections()) == 1
        tmp_state.clear_pending_injections()
        assert len(tmp_state.read_pending_injections()) == 0


class TestSOSStatePersistence:
    def test_save_and_load_sos(self, tmp_state):
        state = SOSState(
            mode="prompt_forge",
            weights={"specificity": 0.25, "constraints": 0.75},
            initial_weights={"specificity": 0.2, "constraints": 0.8},
            orbit=[0.31, 0.35],
            iteration=2,
        )
        tmp_state.save_sos(state)
        loaded = tmp_state.load_sos("prompt_forge")
        assert loaded.weights == {"specificity": 0.25, "constraints": 0.75}
        assert loaded.orbit == [0.31, 0.35]

    def test_load_sos_returns_defaults_when_missing(self, tmp_state):
        loaded = tmp_state.load_sos("prompt_forge")
        assert loaded.mode == "prompt_forge"
        assert loaded.weights == config.MODE_DEFAULTS["prompt_forge"]
        assert loaded.iteration == 0


class TestFileContentCache:
    def test_update_and_read(self, tmp_state):
        tmp_state.update_file_cache("a.py", "content_a")
        assert tmp_state.file_content_cache == {"a.py": "content_a"}

    def test_promotes_on_reupdate(self, tmp_state):
        tmp_state.update_file_cache("a.py", "v1")
        tmp_state.update_file_cache("b.py", "v1")
        tmp_state.update_file_cache("a.py", "v2")  # promote a.py to end
        assert tmp_state._file_cache_order == ["b.py", "a.py"]

    def test_evicts_at_21(self, tmp_state):
        for i in range(21):
            tmp_state.update_file_cache(f"file{i}.py", f"content{i}")
        assert len(tmp_state._file_content_cache) == 20
        assert "file0.py" not in tmp_state._file_content_cache  # first was evicted
        assert "file20.py" in tmp_state._file_content_cache

    def test_defensive_copy(self, tmp_state):
        tmp_state.update_file_cache("a.py", "original")
        copy = tmp_state.file_content_cache
        copy["a.py"] = "modified"
        assert tmp_state._file_content_cache["a.py"] == "original"  # not affected
