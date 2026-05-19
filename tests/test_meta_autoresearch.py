"""Tests for meta-autoresearch and coordination DAG."""

import json
import tempfile
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport

import config
import daemon
from models import ContextEntry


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


class TestMetaAutoResearch:
    def test_load_default_multipliers(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from state import StateManager
        from meta_autoresearch import MetaAutoResearch
        sm = StateManager(state_dir=tmp_path)
        mar = MetaAutoResearch(state_manager=sm)
        mults = mar.load_multipliers()
        assert mults["recurring_problem"] == 1.0
        assert mults["convergence_stall"] == 1.0
        assert mults["knowledge_gap"] == 1.0
        assert mults["weight_collapse"] == 1.0

    def test_save_and_load_multipliers(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from state import StateManager
        from meta_autoresearch import MetaAutoResearch
        sm = StateManager(state_dir=tmp_path)
        mar = MetaAutoResearch(state_manager=sm)
        mar.save_multipliers({"recurring_problem": 0.5, "convergence_stall": 1.2,
                              "knowledge_gap": 1.0, "weight_collapse": 0.8})
        loaded = mar.load_multipliers()
        assert loaded["recurring_problem"] == 0.5
        assert loaded["convergence_stall"] == 1.2

    def test_run_cycle_empty(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from state import StateManager
        from meta_autoresearch import MetaAutoResearch
        sm = StateManager(state_dir=tmp_path)
        mar = MetaAutoResearch(state_manager=sm)
        result = mar.run_cycle()
        assert result["evaluations"] == 0
        assert result["confirmed"] == 0

    def test_evaluate_knowledge_gap_confirmed(self, tmp_path, monkeypatch):
        """When a knowledge_gap hypothesis exists and entries are added, it should be confirmed."""
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from state import StateManager
        from meta_autoresearch import MetaAutoResearch
        sm = StateManager(state_dir=tmp_path)

        # Add a research finding about a knowledge gap
        entry = ContextEntry(
            entry_type="research_finding",
            mode="insight_miner",
            content="Mode orange_team has zero context library entries",
            confidence=0.6,
            tags=["gap", "orange_team"],
        )
        sm.append_context_library("insight_miner", entry)

        # Add an entry to orange_team (filling the gap)
        ot_entry = ContextEntry(
            entry_type="learning",
            mode="orange_team",
            content="Security check adopted",
            confidence=0.8,
            tags=["edge_cases"],
        )
        sm.append_context_library("orange_team", ot_entry)

        mar = MetaAutoResearch(state_manager=sm)
        evals = mar.evaluate_hypotheses()
        assert len(evals) == 1
        assert evals[0]["confirmed"] is True


class TestCoordinationDAG:
    def test_route_security_hotfix_direct(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from state import StateManager
        from coordination_dag import CoordinationDAG
        sm = StateManager(state_dir=tmp_path)
        dag = CoordinationDAG(state_manager=sm)
        route = dag.route({
            "severity": "critical",
            "category": "security",
            "lines_estimate": 50,
            "files_estimate": 1,
        })
        assert route == "DIRECT"

    def test_route_structural_full_dag(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from state import StateManager
        from coordination_dag import CoordinationDAG
        sm = StateManager(state_dir=tmp_path)
        dag = CoordinationDAG(state_manager=sm)
        route = dag.route({
            "category": "structural",
            "lines_estimate": 500,
            "files_estimate": 5,
        })
        assert route == "FULL_DAG"

    def test_route_default_lightweight(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from state import StateManager
        from coordination_dag import CoordinationDAG
        sm = StateManager(state_dir=tmp_path)
        dag = CoordinationDAG(state_manager=sm)
        route = dag.route({
            "severity": "info",
            "lines_estimate": 200,
            "files_estimate": 2,
        })
        assert route == "LIGHTWEIGHT"

    def test_plan_full_dag_phases(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from state import StateManager
        from coordination_dag import CoordinationDAG
        sm = StateManager(state_dir=tmp_path)
        dag = CoordinationDAG(state_manager=sm)
        phases = dag.plan_full_dag({"id": "test-001", "content": "Split daemon.py"})
        assert len(phases) == 6
        assert phases[0]["name"] == "fan_out_spec"
        assert phases[1]["name"] == "im_synthesis"
        assert phases[2]["name"] == "sandbox_presimulation"
        assert phases[3]["name"] == "ot_verification"
        assert phases[4]["name"] == "deliver"
        assert phases[5]["name"] == "post_validation"

    def test_resolve_conflict_pf_wins(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from state import StateManager
        from coordination_dag import CoordinationDAG
        sm = StateManager(state_dir=tmp_path)
        dag = CoordinationDAG(state_manager=sm)
        result = dag.resolve_conflict(
            {"content": "PF says 4 files"},
            {"content": "IM says 5 files"},
            {"prompt_forge": 0.25, "insight_miner": 0.15},
        )
        assert result["winner"] == "prompt_forge"
        assert result["resolution_method"] == "meta_grpo_weight"

    def test_resolve_conflict_close_weights_tiebreak(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from state import StateManager
        from coordination_dag import CoordinationDAG
        sm = StateManager(state_dir=tmp_path)
        dag = CoordinationDAG(state_manager=sm)
        result = dag.resolve_conflict(
            {"content": "PF says A"},
            {"content": "IM says B"},
            {"prompt_forge": 0.20, "insight_miner": 0.18},
        )
        assert result["winner"] == "coach"
        assert result["resolution_method"] == "coach_tiebreak"

    def test_compute_dag_reward(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from state import StateManager
        from coordination_dag import CoordinationDAG
        sm = StateManager(state_dir=tmp_path)
        dag = CoordinationDAG(state_manager=sm)
        reward = dag.compute_dag_reward({
            "planned_phases": 5,
            "completed_phases": 5,
            "conflict_count": 0,
            "route": "FULL_DAG",
        })
        assert reward["reward"] > 0.8  # good execution
        assert reward["completion_rate"] == 1.0

    def test_dag_log_persists(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from state import StateManager
        from coordination_dag import CoordinationDAG
        sm = StateManager(state_dir=tmp_path)
        dag = CoordinationDAG(state_manager=sm)
        dag.route({"id": "log-test", "severity": "info"})
        events = dag.read_dag_log()
        assert len(events) >= 1
        assert events[0]["type"] == "dag_route"


@pytest.mark.asyncio
class TestAPIEndpoints:
    async def test_dag_route_endpoint(self, client):
        TOKEN = getattr(client._transport.app.state, "auth_token", "")
        resp = await client.post("/dag/route",
            json={"id": "test-001", "severity": "critical", "category": "security", "lines_estimate": 30},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert resp.status_code == 200
        assert resp.json()["route"] == "DIRECT"

    async def test_dag_plan_endpoint(self, client):
        TOKEN = getattr(client._transport.app.state, "auth_token", "")
        resp = await client.post("/dag/plan",
            json={"id": "test-002", "content": "Refactor module", "category": "structural"},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert resp.status_code == 200
        assert len(resp.json()["phases"]) == 6

    async def test_meta_ar_multipliers_endpoint(self, client):
        TOKEN = getattr(client._transport.app.state, "auth_token", "")
        resp = await client.get("/meta_autoresearch/multipliers",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert resp.status_code == 200
        mults = resp.json()["multipliers"]
        assert "recurring_problem" in mults

    async def test_dag_log_endpoint(self, client):
        TOKEN = getattr(client._transport.app.state, "auth_token", "")
        # Route something first
        await client.post("/dag/route",
            json={"id": "log-test", "severity": "info"},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        resp = await client.get("/dag/log",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert resp.status_code == 200
        assert resp.json()["count"] >= 1
