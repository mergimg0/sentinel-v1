"""End-to-end test: full injection lifecycle."""

import json
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport

import config
import daemon


@pytest.fixture
def tmp_daemon(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    monkeypatch.setattr(config, "PROJECTS_DIR", tmp_path / "projects")
    monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")

    registry = {"/projects/forgestream": {"port": 9100, "watched_at": "test"}}
    (tmp_path / "registry.json").write_text(json.dumps(registry))

    return daemon.create_app(state_dir=tmp_path)


@pytest_asyncio.fixture
async def client(tmp_daemon):
    transport = ASGITransport(app=tmp_daemon)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
class TestFullInjectionLifecycle:
    async def test_event_to_injection_to_delivery(self, client):
        """Simulate: user prompt -> mode generates insight -> user approves ->
        injected on next prompt."""

        # 1. User sends a prompt in working terminal
        resp = await client.post("/hook/user_prompt", json={
            "prompt": "fix the bug",
            "session_id": "session-1",
            "cwd": "/projects/forgestream",
        })
        assert resp.status_code == 200
        assert resp.json().get("additionalContext", "") == ""

        # 2. Verify event was routed to mode queues
        for mode in config.MODES:
            queue = await client.get(f"/queue/{mode}")
            assert queue.json()["pending_events"] >= 1

        # 3. Mode terminal (Orange Team) generates and submits an insight
        resp = await client.post("/inject", json={
            "insight_id": "ot-2026-0329-001",
            "mode": "orange_team",
            "injectable_text": "[SENTINEL:ORANGE_TEAM] No input validation on user-supplied JSON",
            "confidence": 0.87,
            "project": "forgestream",
        })
        assert resp.json()["status"] == "queued"

        # 4. User sends next prompt — should receive the injection
        resp = await client.post("/hook/user_prompt", json={
            "prompt": "now add the API endpoint",
            "session_id": "session-1",
            "cwd": "/projects/forgestream",
        })
        additional = resp.json().get("additionalContext", "")
        assert "[SENTINEL:ORANGE_TEAM]" in additional
        assert "input validation" in additional

        # 5. Delivered injection is consumed — second prompt gets empty context
        resp = await client.post("/hook/user_prompt", json={
            "prompt": "run the tests",
            "session_id": "session-1",
            "cwd": "/projects/forgestream",
        })
        assert resp.json().get("additionalContext", "") == ""

    async def test_grpo_triggers_every_3_turns(self, client):
        """GRPO should run after every 3 user prompts."""
        for i in range(4):
            await client.post("/hook/user_prompt", json={
                "prompt": f"prompt {i}",
                "session_id": "session-1",
                "cwd": "/projects/forgestream",
            })

        grpo_resp = await client.get("/grpo/prompt_forge")
        data = grpo_resp.json()
        assert data["iteration"] >= 1

    async def test_context_accumulates(self, client):
        """Session context should build up across multiple events."""
        await client.post("/hook/user_prompt", json={
            "prompt": "read the config file",
            "session_id": "s1", "cwd": "/projects/forgestream",
        })
        await client.post("/hook/post_tool", json={
            "tool_name": "Read", "tool_input": {"file_path": "/projects/forgestream/config.py"},
            "tool_output_summary": "File read", "session_id": "s1",
            "cwd": "/projects/forgestream",
        })
        await client.post("/hook/user_prompt", json={
            "prompt": "edit the auth module",
            "session_id": "s1",
            "cwd": "/projects/forgestream",
        })

        ctx = await client.get("/context/prompt_forge")
        data = ctx.json()
        assert data["turn_count"] == 2
        assert "/projects/forgestream/config.py" in data["files_touched"]
        assert len(data["recent_prompts"]) == 2

    async def test_auto_injection_on_short_prompt(self, client):
        """Short prompts should trigger auto-injection with file context.

        E3: Auto-injections are suppressed in cold stage (<10 turns).
        Advance to warming stage first so the auto-injection fires normally.
        """
        # Advance to warming stage (>= 10 turns) to bypass cold-stage suppression
        for i in range(10):
            await client.post("/hook/user_prompt", json={
                "prompt": f"neutral turn {i}",
                "session_id": "s1",
                "cwd": "/projects/forgestream",
            })

        # Create file context via a post_tool event
        await client.post("/hook/post_tool", json={
            "tool_name": "Edit", "tool_input": {"file_path": "/projects/forgestream/auth.py"},
            "tool_output_summary": "Edited", "session_id": "s1",
            "cwd": "/projects/forgestream",
        })

        # Send a short prompt — now in warming stage, auto-injection fires
        resp = await client.post("/hook/user_prompt", json={
            "prompt": "fix bug",
            "session_id": "s1",
            "cwd": "/projects/forgestream",
        })
        additional = resp.json().get("additionalContext", "")
        assert "[SENTINEL:AUTO]" in additional
        assert "/projects/forgestream/auth.py" in additional
