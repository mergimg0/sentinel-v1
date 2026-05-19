"""Tests for Sentinel data models."""

from datetime import datetime, timezone

from models import SentinelEvent, Insight, SOSState, Interaction


class TestSentinelEvent:
    def test_create_user_prompt_event(self):
        event = SentinelEvent(
            event_type="user_prompt",
            session_id="abc-123",
            payload={"prompt": "fix the bug", "cwd": "/project"},
        )
        assert event.event_type == "user_prompt"
        assert event.session_id == "abc-123"
        assert event.payload["prompt"] == "fix the bug"
        assert event.event_id
        assert isinstance(event.timestamp, datetime)

    def test_event_serialization_roundtrip(self):
        event = SentinelEvent(
            event_type="post_tool",
            session_id="abc-123",
            payload={"tool_name": "Edit", "file": "foo.py"},
        )
        data = event.model_dump()
        restored = SentinelEvent.model_validate(data)
        assert restored.event_type == event.event_type
        assert restored.payload == event.payload

    def test_event_json_roundtrip(self):
        event = SentinelEvent(
            event_type="stop",
            session_id="abc-123",
            payload={"transcript_path": "/tmp/transcript.jsonl"},
        )
        json_str = event.model_dump_json()
        restored = SentinelEvent.model_validate_json(json_str)
        assert restored.event_id == event.event_id


class TestInsight:
    def test_create_insight(self):
        insight = Insight(
            insight_id="ot-2026-0329-001",
            mode="orange_team",
            content="No rate limiting on /api/users",
            injectable_text="[SENTINEL:ORANGE_TEAM] No rate limiting on /api/users",
            confidence=0.87,
            severity="critical",
            evidence=["POST /api/users has no throttle middleware"],
            suggested_action="inject",
        )
        assert insight.status == "pending"
        assert insight.outcome is None
        assert insight.resolved_at is None

    def test_insight_status_transitions(self):
        insight = Insight(
            insight_id="pf-2026-0329-001",
            mode="prompt_forge",
            content="Enhanced prompt",
            injectable_text="[SENTINEL:PROMPT_FORGE] Enhanced",
            confidence=0.92,
        )
        assert insight.status == "pending"
        insight.status = "approved"
        assert insight.status == "approved"
        insight.status = "injected"
        insight.resolved_at = datetime.now(timezone.utc)
        assert insight.resolved_at is not None


class TestSOSState:
    def test_create_sos_state(self):
        state = SOSState(
            mode="prompt_forge",
            weights={"specificity": 0.2, "constraints": 0.15},
            initial_weights={"specificity": 0.2, "constraints": 0.15},
        )
        assert state.iteration == 0
        assert state.convergence_gap == 1.0
        assert state.orbit == []

    def test_sos_state_serialization(self):
        state = SOSState(
            mode="orange_team",
            weights={"security": 0.3, "edge_cases": 0.7},
            initial_weights={"security": 0.5, "edge_cases": 0.5},
            orbit=[0.31, 0.35, 0.38],
            iteration=3,
            weight_bounds={"security": (0.1, 0.5), "edge_cases": (0.1, 0.9)},
        )
        data = state.model_dump()
        restored = SOSState.model_validate(data)
        assert restored.orbit == [0.31, 0.35, 0.38]
        assert restored.weight_bounds["security"] == (0.1, 0.5)


class TestInteraction:
    def test_create_interaction(self):
        interaction = Interaction(
            turn=5,
            user_prompt="fix the auth bug",
            injections_delivered=[{"mode": "prompt_forge", "text": "[SENTINEL:PROMPT_FORGE] specify file path"}],
            user_correction=False,
            task_completed=True,
        )
        assert interaction.turn == 5
        assert interaction.task_completed is True
        assert interaction.response_quality is None
