"""Tests for FORGESTREAM_TEST_MODE semantics (OT ID1 fix)."""

import json
import pytest
import pytest_asyncio
from unittest.mock import patch
from httpx import AsyncClient, ASGITransport

import config
import daemon
from tests.forgestream_fixtures import ForgeStreamFixtures


class TestTestModeSemantics:
    """Verify TEST_MODE force-enables bridge and provides fixture seeding."""

    def test_bridge_enabled_when_test_mode(self):
        """TEST_MODE=true forces bridge enabled regardless of BRIDGE_ENABLED."""
        from daemon_forgestream_api import _bridge_enabled
        with patch.object(config, "FORGESTREAM_TEST_MODE", True):
            with patch.object(config, "FORGESTREAM_BRIDGE_ENABLED", False):
                assert _bridge_enabled() is True

    def test_bridge_uses_config_when_no_test_mode(self):
        """Without TEST_MODE, bridge follows BRIDGE_ENABLED."""
        from daemon_forgestream_api import _bridge_enabled
        with patch.object(config, "FORGESTREAM_TEST_MODE", False):
            with patch.object(config, "FORGESTREAM_BRIDGE_ENABLED", False):
                assert _bridge_enabled() is False
            with patch.object(config, "FORGESTREAM_BRIDGE_ENABLED", True):
                assert _bridge_enabled() is True

    def test_fixtures_can_seed_state(self, tmp_path):
        """ForgeStreamFixtures.seed_state_dir() populates meeting data."""
        fixtures = ForgeStreamFixtures()
        fixtures.seed_state_dir(tmp_path, n_meetings=5)
        meetings_path = tmp_path / "forgestream_meetings.jsonl"
        assert meetings_path.exists()
        lines = meetings_path.read_text().splitlines()
        assert len(lines) == 5

    def test_fixtures_generate_event_stream(self):
        """Fixtures produce realistic event streams."""
        fixtures = ForgeStreamFixtures()
        events = fixtures.generate_event_stream(n_events=20)
        assert len(events) == 20
        types = {e["payload"]["forgestream_type"] for e in events}
        assert "claim" in types

    def test_fixtures_meeting_trajectories(self):
        """Fixtures support rising, falling, stalling trajectories."""
        fixtures = ForgeStreamFixtures()
        rising = fixtures.generate_meeting_sequence(10, "rising")
        assert rising[-1]["e_meso"] > rising[0]["e_meso"]
        falling = fixtures.generate_meeting_sequence(10, "falling")
        assert falling[-1]["e_meso"] < falling[0]["e_meso"]


# --- HTTP Endpoint Tests (Residual 2 + 3 fix) ---

@pytest.fixture
def test_mode_daemon(tmp_path, monkeypatch):
    """Daemon with TEST_MODE=true and BRIDGE_ENABLED=false."""
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    monkeypatch.setattr(config, "PROJECTS_DIR", tmp_path / "projects")
    monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
    monkeypatch.setattr(config, "FORGESTREAM_TEST_MODE", True)
    monkeypatch.setattr(config, "FORGESTREAM_BRIDGE_ENABLED", False)

    registry = {"/projects/forgestream": {"port": 9100, "watched_at": "test"}}
    (tmp_path / "registry.json").write_text(json.dumps(registry))

    return daemon.create_app(state_dir=tmp_path)


@pytest_asyncio.fixture
async def test_mode_client(test_mode_daemon):
    transport = ASGITransport(app=test_mode_daemon)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
class TestTestModeEndpoints:
    """Residual 2: HTTP endpoint tests for /test/ routes."""

    async def test_seed_endpoint_returns_200(self, test_mode_client):
        """POST /test/forgestream_seed returns 200 and seeds data."""
        resp = await test_mode_client.post("/test/forgestream_seed")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "seeded"
        assert data["meetings"] == 10

    async def test_reset_endpoint_returns_200(self, test_mode_client):
        """POST /test/forgestream_reset returns 200."""
        # Seed first, then reset
        await test_mode_client.post("/test/forgestream_seed")
        resp = await test_mode_client.post("/test/forgestream_reset")
        assert resp.status_code == 200
        assert resp.json()["status"] == "reset"

    async def test_bridge_routes_available_in_test_mode(self, test_mode_client):
        """Residual 3: ForgeStream routes are registered even with BRIDGE_ENABLED=false."""
        # meeting_start should be available (not 404)
        resp = await test_mode_client.post("/api/forgestream_meeting_start", json={
            "project_path": "/projects/forgestream",
            "meeting_name": "test-meeting",
        })
        assert resp.status_code == 200
        assert resp.json()["status"] != "bridge_disabled"

    async def test_seed_then_meta_grpo_has_data(self, test_mode_client):
        """After seeding, Meta-GRPO² endpoint returns trajectory data."""
        await test_mode_client.post("/test/forgestream_seed")
        resp = await test_mode_client.get("/api/forgestream_meta_grpo")
        assert resp.status_code == 200
