"""Tests for Braintrust forwarder and context library pre-seeding."""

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


class TestBraintrustForwarder:
    def test_forwarder_noop_without_api_key(self, monkeypatch):
        """Forwarder should be a no-op when BRAINTRUST_API_KEY is not set."""
        monkeypatch.delenv("BRAINTRUST_API_KEY", raising=False)
        from braintrust_forwarder import BraintrustForwarder
        fwd = BraintrustForwarder(api_key="")
        assert not fwd.available

    def test_forwarder_available_with_api_key(self):
        """Forwarder should be available when API key is set."""
        from braintrust_forwarder import BraintrustForwarder
        fwd = BraintrustForwarder(api_key="test-key-123")
        assert fwd.available

    def test_circuit_breaker_opens(self):
        """Circuit breaker should open after max_failures."""
        from braintrust_forwarder import CircuitBreaker
        cb = CircuitBreaker(max_failures=3, reset_timeout=300.0)
        assert cb.allow()
        cb.record_failure()
        cb.record_failure()
        assert cb.allow()  # still under threshold
        cb.record_failure()
        assert not cb.allow()  # now open
        assert cb.state == "open"

    def test_circuit_breaker_resets(self):
        """Circuit breaker should reset after timeout."""
        import time
        from braintrust_forwarder import CircuitBreaker
        cb = CircuitBreaker(max_failures=2, reset_timeout=0.1)
        cb.record_failure()
        cb.record_failure()
        assert not cb.allow()
        time.sleep(0.15)
        assert cb.allow()

    @pytest.mark.asyncio
    async def test_forward_noop(self):
        """Forward should silently return when no API key."""
        from braintrust_forwarder import BraintrustForwarder
        fwd = BraintrustForwarder(api_key="")
        # Should not raise
        await fwd.forward("test", {"data": "value"})
        await fwd.forward_thinking("some thinking")
        await fwd.forward_prompt("some prompt", turn=1)
        await fwd.forward_scoring(
            turn=1, response_quality=0.7, user_correction=False,
            task_completed=True, adopted=[], dismissed=[],
        )

    def test_daemon_state_has_braintrust(self, tmp_path, monkeypatch):
        """DaemonState should have a braintrust forwarder."""
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        monkeypatch.delenv("BRAINTRUST_API_KEY", raising=False)
        from daemon_state import DaemonState
        ds = DaemonState(state_dir=tmp_path)
        assert hasattr(ds, "braintrust")
        assert not ds.braintrust.available


@pytest.mark.asyncio
class TestContextLibraryPreSeed:
    async def test_preseed_prompt_forge(self, client):
        """Pre-seed prompt_forge context library."""
        TOKEN = getattr(client._transport.app.state, "auth_token", "")
        resp = await client.post(
            "/context_library/prompt_forge",
            json={
                "content": "User values specificity and explicit constraints over simplification.",
                "confidence": 0.8,
                "tags": ["specificity", "adopted"],
                "entry_type": "learning",
            },
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "added"

        # Verify it's in the library
        lib = await client.get(
            "/context_library/prompt_forge",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert lib.json()["count"] == 1

    async def test_preseed_orange_team(self, client):
        """Pre-seed orange_team context library."""
        TOKEN = getattr(client._transport.app.state, "auth_token", "")
        resp = await client.post(
            "/context_library/orange_team",
            json={
                "content": "Edge case detection adopted more than generic security warnings.",
                "confidence": 0.8,
                "tags": ["edge_cases", "adopted"],
                "entry_type": "learning",
            },
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert resp.json()["status"] == "added"

    async def test_preseed_arch_sentinel(self, client):
        """Pre-seed arch_sentinel context library."""
        TOKEN = getattr(client._transport.app.state, "auth_token", "")
        resp = await client.post(
            "/context_library/arch_sentinel",
            json={
                "content": "Integration mapping catches blockers that synthesis and adversarial testing miss.",
                "confidence": 0.9,
                "tags": ["coherence", "adopted"],
                "entry_type": "learning",
            },
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert resp.json()["status"] == "added"

    async def test_preseed_token_economist(self, client):
        """Pre-seed token_economist context library."""
        TOKEN = getattr(client._transport.app.state, "auth_token", "")
        resp = await client.post(
            "/context_library/token_economist",
            json={
                "content": "daemon.py re-reads were 37% of all waste. File splitting reduces re-read cost by 70%.",
                "confidence": 0.9,
                "tags": ["read_efficiency", "adopted"],
                "entry_type": "learning",
            },
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert resp.json()["status"] == "added"

    async def test_preseed_entries_persist(self, client):
        """Pre-seeded entries should be accessible via context library API."""
        TOKEN = getattr(client._transport.app.state, "auth_token", "")
        # Seed
        await client.post(
            "/context_library/prompt_forge",
            json={"content": "test entry", "confidence": 0.7, "tags": ["test"]},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        await client.post(
            "/context_library/prompt_forge",
            json={"content": "second entry", "confidence": 0.8, "tags": ["test2"]},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        # Read
        lib = await client.get(
            "/context_library/prompt_forge",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        data = lib.json()
        assert data["count"] == 2
        assert any("test entry" in e["content"] for e in data["entries"])
