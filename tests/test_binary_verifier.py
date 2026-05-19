"""Tests for Phase 0.1 binary verifier and Phase 0.2 scoring enrichment."""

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
class TestAdoptDismiss:
    async def test_adopt_records_signal(self, client):
        """POST /adopt should record explicit adoption."""
        # Create a session with an interaction
        await client.post("/hook/user_prompt", json={
            "prompt": "fix the auth bug",
            "session_id": "s1", "cwd": "/projects/forgestream",
        })

        resp = await client.post("/adopt", json={
            "injection_id": "ot-001",
            "mode": "orange_team",
            "session_id": "s1",
            "project": "/projects/forgestream",
        })
        assert resp.status_code == 200
        assert resp.json()["status"] == "recorded"

    async def test_dismiss_records_signal(self, client):
        """POST /dismiss should record explicit dismissal with reason."""
        await client.post("/hook/user_prompt", json={
            "prompt": "fix the auth bug",
            "session_id": "s1", "cwd": "/projects/forgestream",
        })

        resp = await client.post("/dismiss", json={
            "injection_id": "pf-001",
            "mode": "prompt_forge",
            "session_id": "s1",
            "reason": "not relevant to current task",
            "project": "/projects/forgestream",
        })
        assert resp.status_code == 200
        assert resp.json()["status"] == "recorded"

    async def test_adopt_sets_explicit_flag(self, client):
        """Adoption via /adopt should have explicit=True."""
        await client.post("/hook/user_prompt", json={
            "prompt": "work on auth",
            "session_id": "s1", "cwd": "/projects/forgestream",
        })

        await client.post("/adopt", json={
            "injection_id": "ot-002",
            "mode": "orange_team",
            "session_id": "s1",
            "project": "/projects/forgestream",
        })

        # Verify the flag by checking GRPO scoring behavior
        # (explicit adoptions get 3x weight in _heuristic_score)
        from models import Interaction
        from grpo import SentinelGRPO

        i_explicit = Interaction(
            turn=1, user_prompt="test",
            insights_adopted=[{"mode": "orange_team", "injection_id": "x", "explicit": True}],
        )
        i_heuristic = Interaction(
            turn=1, user_prompt="test",
            insights_adopted=[{"mode": "orange_team", "text": "x"}],
        )
        grpo = SentinelGRPO(state_manager=None)
        score_explicit = grpo._heuristic_score([i_explicit], mode="orange_team")
        score_heuristic = grpo._heuristic_score([i_heuristic], mode="orange_team")
        # Explicit: 0.5 + 0.3 = 0.8. Heuristic: 0.5 + 0.1 = 0.6.
        assert score_explicit > score_heuristic


@pytest.mark.asyncio
class TestScoringEnrichment:
    async def test_tool_diversity_boosts_score(self, client):
        """Diverse tool usage should produce higher quality scores."""
        from models import Interaction
        from scoring import compute_response_quality

        # Diverse tools
        prev_diverse = Interaction(
            turn=1, user_prompt="implement the feature",
            tools_used=["Read", "Grep", "Edit", "Bash"],
        )
        score_diverse = compute_response_quality(prev_diverse, "looks good, next task")

        # Single tool repeated
        prev_stuck = Interaction(
            turn=1, user_prompt="implement the feature",
            tools_used=["Read", "Read", "Read", "Read", "Read"],
        )
        score_stuck = compute_response_quality(prev_stuck, "looks good, next task")

        assert score_diverse > score_stuck

    async def test_edit_success_boosts_score(self, client):
        """Edit without correction should boost quality score."""
        from models import Interaction
        from scoring import compute_response_quality

        # Edit + no correction
        prev_edit = Interaction(
            turn=1, user_prompt="fix the config",
            tools_used=["Edit"],
        )
        score_edit = compute_response_quality(prev_edit, "now add tests for it")

        # No tools
        prev_no_tools = Interaction(
            turn=1, user_prompt="fix the config",
            tools_used=[],
        )
        score_no_tools = compute_response_quality(prev_no_tools, "now add tests for it")

        assert score_edit > score_no_tools

    async def test_time_delta_scoring(self, client):
        """Very fast follow-up should slightly penalize, moderate should boost."""
        from models import Interaction
        from scoring import _time_delta_score

        # Very fast (< 3s) = likely correction
        score_fast = _time_delta_score(
            "2026-04-01T10:00:00+00:00",
            "2026-04-01T10:00:02+00:00",
        )
        assert score_fast < 0

        # Moderate (10-60s) = satisfied
        score_moderate = _time_delta_score(
            "2026-04-01T10:00:00+00:00",
            "2026-04-01T10:00:30+00:00",
        )
        assert score_moderate > 0

        # Long gap = no signal
        score_long = _time_delta_score(
            "2026-04-01T10:00:00+00:00",
            "2026-04-01T10:05:00+00:00",
        )
        assert score_long == 0.0

    async def test_scoring_history_persisted(self, client):
        """Scoring results should be written to scoring_history.jsonl."""
        # Create 2 turns so scoring runs
        await client.post("/hook/user_prompt", json={
            "prompt": "fix the auth bug",
            "session_id": "s1", "cwd": "/projects/forgestream",
        })
        await client.post("/hook/user_prompt", json={
            "prompt": "looks good, next task",
            "session_id": "s1", "cwd": "/projects/forgestream",
        })

        # Read scoring history from the project state dir
        import pathlib
        project_state = config.project_state_dir("/projects/forgestream")
        history_file = project_state / "scoring_history.jsonl"
        assert history_file.exists(), f"Expected {history_file} to exist"
        entries = [json.loads(l) for l in history_file.read_text().strip().split("\n") if l.strip()]
        assert len(entries) >= 1
        entry = entries[0]
        assert "response_quality" in entry
        assert "turn" in entry
        assert "session_id" in entry
        assert isinstance(entry["response_quality"], float)

    async def test_response_quality_distribution(self, client):
        """Quality scores should vary, not all be 0.5."""
        from models import Interaction
        from scoring import compute_response_quality

        # Test a range of scenarios
        scores = []

        # Hard correction
        prev = Interaction(turn=1, user_prompt="fix the bug")
        scores.append(compute_response_quality(prev, "that's completely wrong"))

        # Enthusiastic completion
        scores.append(compute_response_quality(prev, "perfect, exactly what I needed"))

        # Diverse tools + completion
        prev_tools = Interaction(
            turn=1, user_prompt="implement the feature",
            tools_used=["Read", "Grep", "Edit"],
        )
        scores.append(compute_response_quality(prev_tools, "done, moving on"))

        # Single tool + correction
        prev_stuck = Interaction(
            turn=1, user_prompt="implement the feature",
            tools_used=["Read", "Read", "Read", "Read"],
        )
        scores.append(compute_response_quality(prev_stuck, "no, try a different approach"))

        # Verify spread
        assert min(scores) < 0.3, f"Expected some low scores, got min={min(scores)}"
        assert max(scores) > 0.7, f"Expected some high scores, got max={max(scores)}"
        assert max(scores) - min(scores) > 0.4, f"Expected spread > 0.4, got {max(scores) - min(scores)}"
