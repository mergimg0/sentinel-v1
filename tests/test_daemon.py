"""Integration tests for Sentinel daemon endpoints."""

import json
from concurrent.futures import ThreadPoolExecutor
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport

import config
import daemon
from daemon_hooks import log_event


@pytest.fixture
def tmp_daemon(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    monkeypatch.setattr(config, "PROJECTS_DIR", tmp_path / "projects")
    monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")

    # Register a test project so events get routed
    registry = {"/projects/forgestream": {"port": 9100, "watched_at": "test"}}
    (tmp_path / "registry.json").write_text(json.dumps(registry))

    app = daemon.create_app(state_dir=tmp_path)
    return app


@pytest_asyncio.fixture
async def client(tmp_daemon):
    transport = ASGITransport(app=tmp_daemon)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def test_log_event_preserves_concurrent_writes(tmp_path):
    log_path = tmp_path / "event_log.jsonl"

    def _write(i: int) -> None:
        log_event(log_path, "race", {"i": i})

    with ThreadPoolExecutor(max_workers=20) as pool:
        list(pool.map(_write, range(50)))

    rows = [json.loads(line) for line in log_path.read_text().splitlines() if line]
    assert len(rows) == 50
    assert sorted(row["i"] for row in rows) == list(range(50))


@pytest.mark.asyncio
class TestHookUserPrompt:
    async def test_receives_prompt_event(self, client):
        resp = await client.post("/hook/user_prompt", json={
            "prompt": "fix the auth bug",
            "session_id": "abc-123",
            "cwd": "/projects/forgestream",
        })
        assert resp.status_code == 200

    async def test_returns_empty_when_no_injections(self, client):
        resp = await client.post("/hook/user_prompt", json={
            "prompt": "test",
            "session_id": "abc-123", "cwd": "/projects/forgestream",
        })
        data = resp.json()
        assert data.get("additionalContext", "") == ""

    async def test_returns_pending_injections(self, client):
        await client.post("/inject", json={
            "insight_id": "ot-001",
            "mode": "orange_team",
            "injectable_text": "[SENTINEL:ORANGE_TEAM] Check rate limits",
            "confidence": 0.87,
            "project": "forgestream",
        })
        resp = await client.post("/hook/user_prompt", json={
            "prompt": "test",
            "session_id": "abc-123", "cwd": "/projects/forgestream",
        })
        data = resp.json()
        assert "[SENTINEL:ORANGE_TEAM]" in data.get("additionalContext", "")

    async def test_injection_consumed_after_delivery(self, client):
        """Delivered injections are removed from the pending queue."""
        await client.post("/inject", json={
            "insight_id": "pf-001",
            "mode": "prompt_forge",
            "injectable_text": "[SENTINEL:PROMPT_FORGE] Add file paths",
            "confidence": 0.92,
            "project": "forgestream",
        })
        # First HTTP call delivers the injection
        resp1 = await client.post("/hook/user_prompt", json={
            "prompt": "test1", "session_id": "abc-123", "cwd": "/projects/forgestream",
        })
        assert "[SENTINEL:PROMPT_FORGE]" in resp1.json().get("additionalContext", "")

        # Second HTTP call: injection was consumed by first delivery
        resp2 = await client.post("/hook/user_prompt", json={
            "prompt": "test2", "session_id": "abc-123", "cwd": "/projects/forgestream",
        })
        assert resp2.json().get("additionalContext", "") == ""


@pytest.mark.asyncio
class TestHookPreTool:
    async def test_receives_pre_tool_event(self, client):
        resp = await client.post("/hook/pre_tool", json={
            "tool_name": "Agent",
            "tool_input": {"prompt": "research auth patterns", "subagent_type": "oracle"},
            "session_id": "abc-123", "cwd": "/projects/forgestream",
        })
        assert resp.status_code == 200


@pytest.mark.asyncio
class TestHookPostTool:
    async def test_receives_post_tool_event(self, client):
        resp = await client.post("/hook/post_tool", json={
            "tool_name": "Edit",
            "tool_input": {"file_path": "auth.py"},
            "tool_output_summary": "File edited",
            "session_id": "abc-123", "cwd": "/projects/forgestream",
        })
        assert resp.status_code == 200


@pytest.mark.asyncio
class TestHookStop:
    async def test_receives_stop_event(self, client):
        resp = await client.post("/hook/stop", json={
            "session_id": "abc-123",
            "transcript_path": "/tmp/transcript.jsonl",
        })
        assert resp.status_code == 200


@pytest.mark.asyncio
class TestInjectEndpoint:
    async def test_submit_injection(self, client):
        resp = await client.post("/inject", json={
            "insight_id": "ot-001",
            "mode": "orange_team",
            "injectable_text": "[SENTINEL:ORANGE_TEAM] Rate limit check",
            "confidence": 0.87,
            "project": "forgestream",
        })
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "queued"


@pytest.mark.asyncio
class TestContextEndpoint:
    async def test_get_context_for_mode(self, client):
        await client.post("/hook/user_prompt", json={
            "prompt": "fix auth bug", "session_id": "abc-123", "cwd": "/project",
        })
        resp = await client.get("/context/prompt_forge")
        assert resp.status_code == 200
        data = resp.json()
        assert "turn_count" in data
        assert "recent_prompts" in data


@pytest.mark.asyncio
class TestHydrateEndpoint:
    async def test_hydrate_returns_structure(self, client):
        resp = await client.get("/context/prompt_forge/hydrate")
        assert resp.status_code == 200
        data = resp.json()
        assert "recent_turns" in data
        assert "session_context" in data


@pytest.mark.asyncio
class TestMetaGRPOEndpoints:
    async def test_meta_grpo_get(self, client):
        resp = await client.get("/meta_grpo")
        assert resp.status_code == 200
        data = resp.json()
        assert "meta_weights" in data
        assert "orbit" in data
        assert "modes" in data

    async def test_meta_grpo_tune(self, client):
        # Send some prompts first to create project state
        for i in range(3):
            await client.post("/hook/user_prompt", json={
                "prompt": f"task {i}", "session_id": "s1", "cwd": "/projects/forgestream",
            })
        resp = await client.post("/meta_grpo/tune")
        assert resp.status_code == 200
        data = resp.json()
        assert "meta_weights" in data
        assert "mode_stats" in data
        # SOS: all weights positive
        for w in data["meta_weights"].values():
            assert w > 0

    async def test_meta_grpo_interference(self, client):
        resp = await client.get("/meta_grpo/interference")
        assert resp.status_code == 200
        data = resp.json()
        assert "interferences" in data
        assert "count" in data


@pytest.mark.asyncio
class TestAutoResearchEndpoints:
    async def test_autoresearch_status(self, client):
        resp = await client.get("/autoresearch/status")
        assert resp.status_code == 200
        data = resp.json()
        assert "enabled" in data
        assert "interval_minutes" in data
        assert isinstance(data["interval_minutes"], int)

    async def test_autoresearch_run(self, client):
        resp = await client.post("/autoresearch/run")
        assert resp.status_code == 200
        data = resp.json()
        assert "cycle" in data
        assert "findings" in data
        assert "count" in data
        assert isinstance(data["count"], int)


@pytest.mark.asyncio
class TestScoringHistoryEndpoint:
    async def test_scoring_history(self, client):
        resp = await client.get("/scoring/history")
        assert resp.status_code == 200
        data = resp.json()
        assert "scores" in data
        assert "count" in data
        assert isinstance(data["scores"], list)


@pytest.mark.asyncio
class TestHealthEndpoint:
    async def test_health_check(self, client):
        resp = await client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert "modes" in data
