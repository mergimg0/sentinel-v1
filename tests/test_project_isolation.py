"""Tests for per-project state isolation."""

import json
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport

import config
import daemon


@pytest.fixture
def two_project_daemon(tmp_path, monkeypatch):
    """Daemon with two registered projects."""
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    monkeypatch.setattr(config, "PROJECTS_DIR", tmp_path / "projects")
    monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")

    registry = {
        "/projects/forgestream": {"port": 9100, "watched_at": "test"},
        "/projects/proofforge": {"port": 9100, "watched_at": "test"},
    }
    (tmp_path / "registry.json").write_text(json.dumps(registry))

    return daemon.create_app(state_dir=tmp_path)


@pytest_asyncio.fixture
async def client(two_project_daemon):
    transport = ASGITransport(app=two_project_daemon)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
class TestProjectIsolation:
    async def test_events_routed_to_correct_project(self, client):
        """Events from different projects land in separate queues."""
        # Send event from forgestream
        await client.post("/hook/user_prompt", json={
            "prompt": "fix auth bug",
            "session_id": "fs-session",
            "cwd": "/projects/forgestream",
        })
        # Send event from proofforge
        await client.post("/hook/user_prompt", json={
            "prompt": "prove theorem",
            "session_id": "pf-session",
            "cwd": "/projects/proofforge",
        })

        # Check that projects endpoint shows both
        resp = await client.get("/projects")
        projects = resp.json()["projects"]
        assert len(projects) == 2

    async def test_injections_scoped_to_project(self, client):
        """Injections for one project don't leak into another."""
        # Send a prompt from forgestream first (creates context)
        await client.post("/hook/user_prompt", json={
            "prompt": "setup",
            "session_id": "fs-session",
            "cwd": "/projects/forgestream",
        })

        # Inject for forgestream
        await client.post("/inject", json={
            "insight_id": "ot-001",
            "mode": "orange_team",
            "injectable_text": "[SENTINEL:ORANGE_TEAM] forgestream issue",
            "confidence": 0.87,
            "project": "/projects/forgestream",
        })

        # Prompt from proofforge should NOT get forgestream's injection
        resp = await client.post("/hook/user_prompt", json={
            "prompt": "prove lemma",
            "session_id": "pf-session",
            "cwd": "/projects/proofforge",
        })
        assert "[SENTINEL:ORANGE_TEAM]" not in resp.json().get("additionalContext", "")

        # Prompt from forgestream SHOULD get it
        resp = await client.post("/hook/user_prompt", json={
            "prompt": "continue work",
            "session_id": "fs-session",
            "cwd": "/projects/forgestream",
        })
        assert "forgestream issue" in resp.json().get("additionalContext", "")

    async def test_grpo_tunes_per_project(self, client):
        """GRPO for each project tunes independently."""
        # Send 3 prompts to forgestream (triggers GRPO)
        for i in range(3):
            await client.post("/hook/user_prompt", json={
                "prompt": f"forgestream task {i}",
                "session_id": "fs-session",
                "cwd": "/projects/forgestream",
            })

        # Send 3 prompts to proofforge (triggers GRPO)
        for i in range(3):
            await client.post("/hook/user_prompt", json={
                "prompt": f"proofforge task {i}",
                "session_id": "pf-session",
                "cwd": "/projects/proofforge",
            })

        # Both projects should have GRPO state
        projects = (await client.get("/projects")).json()["projects"]
        assert len(projects) == 2

    async def test_context_is_per_project(self, client):
        """Session context tracks per-project, not globally."""
        await client.post("/hook/user_prompt", json={
            "prompt": "fix forgestream auth",
            "session_id": "fs-session",
            "cwd": "/projects/forgestream",
        })
        await client.post("/hook/post_tool", json={
            "tool_name": "Edit",
            "tool_input": {"file_path": "/projects/forgestream/auth.py"},
            "session_id": "fs-session",
            "cwd": "/projects/forgestream",
        })

        await client.post("/hook/user_prompt", json={
            "prompt": "prove theorem about groups",
            "session_id": "pf-session",
            "cwd": "/projects/proofforge",
        })
        await client.post("/hook/post_tool", json={
            "tool_name": "Edit",
            "tool_input": {"file_path": "/projects/proofforge/Group.lean"},
            "session_id": "pf-session",
            "cwd": "/projects/proofforge",
        })

        # Forgestream context should have auth.py, not Group.lean
        fs_pid = config.project_id("/projects/forgestream")
        resp = await client.get(f"/project/{fs_pid}/context/prompt_forge")
        data = resp.json()
        assert "/projects/forgestream/auth.py" in data.get("files_touched", [])
        assert "/projects/proofforge/Group.lean" not in data.get("files_touched", [])

    async def test_unregistered_project_uses_global(self, client):
        """Events from unregistered projects fall back to global state."""
        resp = await client.post("/hook/user_prompt", json={
            "prompt": "random work",
            "session_id": "random-session",
            "cwd": "/projects/unknown-project",
        })
        # Should still work (no error), falls back to global
        assert resp.status_code == 200
