"""Tests for Batch 4: cross_project, neural_training_pipeline, novelty_engine."""

import json
import pytest
import pytest_asyncio
from pathlib import Path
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


# --- Cross-Project Transfer ---

class TestCrossProject:
    def test_list_projects_empty(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        from cross_project import CrossProjectTransfer
        cpt = CrossProjectTransfer(state_dir=tmp_path)
        assert cpt.list_projects() == []

    def test_compare_profiles_needs_two(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        from cross_project import CrossProjectTransfer
        cpt = CrossProjectTransfer(state_dir=tmp_path)
        assert cpt.compare_profiles(["only-one"]) == {}

    def test_auto_seed_empty(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        from cross_project import CrossProjectTransfer
        cpt = CrossProjectTransfer(state_dir=tmp_path)
        assert cpt.auto_seed_new_project("new-project") == {}

    def test_detect_transferable_empty(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        from cross_project import CrossProjectTransfer
        cpt = CrossProjectTransfer(state_dir=tmp_path)
        assert cpt.detect_transferable() == []

    def test_pearson_flat(self):
        from cross_project import CrossProjectTransfer
        assert CrossProjectTransfer._pearson([0.5, 0.5, 0.5]) == 0.0

    def test_pearson_trending(self):
        from cross_project import CrossProjectTransfer
        corr = CrossProjectTransfer._pearson([0.1, 0.3, 0.5, 0.7])
        assert corr > 0.9  # strong upward trend


# --- Neural Training Pipeline ---

class TestNeuralTrainingPipeline:
    def test_record_and_read(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        from neural_training_pipeline import NeuralTrainingPipeline
        p = NeuralTrainingPipeline(state_dir=tmp_path)
        p.record_training_example(
            injection_text="[SENTINEL:OT] check auth",
            mode="orange_team", category="security",
            context_prompt="fix the bug", adopted=True,
            response_quality=0.8, explicit=True,
        )
        examples = p.read_all_examples()
        assert len(examples) == 1
        assert examples[0]["adopted"] is True
        assert examples[0]["explicit"] is True

    def test_readiness_not_ready(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        from neural_training_pipeline import NeuralTrainingPipeline
        p = NeuralTrainingPipeline(state_dir=tmp_path)
        r = p.compute_readiness()
        assert r["ready"] is False
        assert r["total_examples"] == 0

    def test_export_insufficient(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        from neural_training_pipeline import NeuralTrainingPipeline
        p = NeuralTrainingPipeline(state_dir=tmp_path)
        result = p.export_dataset(min_examples=10)
        assert "error" in result

    def test_export_with_data(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        from neural_training_pipeline import NeuralTrainingPipeline
        p = NeuralTrainingPipeline(state_dir=tmp_path)
        for i in range(20):
            p.record_training_example(
                injection_text=f"injection {i}", mode="orange_team",
                category="security", context_prompt=f"prompt {i}",
                adopted=i % 2 == 0, response_quality=0.5 + (i % 5) * 0.1,
            )
        result = p.export_dataset(min_examples=10)
        assert "train" in result
        assert "eval" in result
        assert result["stats"]["total"] == 20
        assert result["stats"]["train_size"] == 16
        assert result["stats"]["eval_size"] == 4

    def test_generate_training_script(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        from neural_training_pipeline import NeuralTrainingPipeline
        p = NeuralTrainingPipeline(state_dir=tmp_path)
        script = p.generate_training_script()
        assert "distilbert-base-uncased" in script
        assert "training_data.jsonl" in script
        assert "def main():" in script


# --- Novelty Engine ---

class TestNoveltyEngine:
    def test_scan_empty(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from state import StateManager
        from novelty_engine import NoveltyEngine
        sm = StateManager(state_dir=tmp_path)
        engine = NoveltyEngine(state_manager=sm)
        result = engine.run_cycle()
        assert result["opportunities"] >= 0

    def test_track_novelty(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from state import StateManager
        from novelty_engine import NoveltyEngine
        sm = StateManager(state_dir=tmp_path)
        engine = NoveltyEngine(state_manager=sm)
        engine.track_novelty("n-001", "Add tool diversity scoring", status="proposed")
        novelties = engine.read_novelties()
        assert len(novelties) == 1
        assert novelties[0]["novelty_id"] == "n-001"
        assert novelties[0]["status"] == "proposed"

    def test_filter_novelties_by_status(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from state import StateManager
        from novelty_engine import NoveltyEngine
        sm = StateManager(state_dir=tmp_path)
        engine = NoveltyEngine(state_manager=sm)
        engine.track_novelty("n-001", "Proposed one", status="proposed")
        engine.track_novelty("n-002", "Implemented one", status="implemented")
        assert len(engine.read_novelties(status="proposed")) == 1
        assert len(engine.read_novelties(status="implemented")) == 1

    def test_detect_oscillation(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "STATE_DIR", tmp_path)
        monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
        (tmp_path / "registry.json").write_text("{}")
        from novelty_engine import NoveltyEngine
        engine = NoveltyEngine.__new__(NoveltyEngine)
        engine.novelty_log = tmp_path / "novelty_log.jsonl"
        engine.implemented_log = tmp_path / "novelty_implemented.jsonl"
        # Simulate oscillating orbit
        grpo_state = {
            "prompt_forge": {
                "orbit": [0.5, 0.53, 0.5, 0.53, 0.5, 0.53],
                "convergence_gap": 0.5,
                "iteration": 20,
                "extraction_accept_rate": 0.5,
            },
        }
        opps = engine.scan_for_opportunities([], grpo_state, [])
        osc = [o for o in opps if o["type"] == "oscillation"]
        assert len(osc) == 1
        assert "prompt_forge" in osc[0]["description"]


# --- API Endpoints ---

@pytest.mark.asyncio
class TestBatch4Endpoints:
    async def test_heartbeat(self, client):
        TOKEN = getattr(client._transport.app.state, "auth_token", "")
        resp = await client.get("/grpo/heartbeat",
            headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 200
        data = resp.json()
        assert "modes" in data
        assert "overall" in data

    async def test_tipping(self, client):
        TOKEN = getattr(client._transport.app.state, "auth_token", "")
        resp = await client.get("/grpo/tipping",
            headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 200
        assert "alerts" in resp.json()

    async def test_neural_readiness(self, client):
        TOKEN = getattr(client._transport.app.state, "auth_token", "")
        resp = await client.get("/neural/readiness",
            headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 200
        assert resp.json()["ready"] is False

    async def test_novelty_scan(self, client):
        TOKEN = getattr(client._transport.app.state, "auth_token", "")
        resp = await client.post("/novelty/scan",
            headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 200
        assert "opportunities" in resp.json()

    async def test_novelty_list(self, client):
        TOKEN = getattr(client._transport.app.state, "auth_token", "")
        resp = await client.get("/novelty/list",
            headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 200
        assert "novelties" in resp.json()

    async def test_cross_project_transferable(self, client):
        TOKEN = getattr(client._transport.app.state, "auth_token", "")
        resp = await client.get("/cross_project/transferable",
            headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 200
        assert "transferable" in resp.json()
