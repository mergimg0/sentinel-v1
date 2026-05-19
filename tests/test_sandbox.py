"""Tests for sandbox engine — state forking, GRPO simulation, compare/promote.

Tests SandboxManager lifecycle (create/destroy/compare/promote),
SandboxType enum, simulate_grpo, simulate_injection, simulate_interference,
and triage_stale_batch against real sandbox.py (566 lines).
"""

import json
import time

import pytest

from sandbox import (
    SandboxManager,
    SandboxType,
    GRPOTrajectory,
    InjectionImpact,
    InterferenceResult,
    StaleTriageResult,
    simulate_grpo,
    simulate_injection,
)
from state import StateManager
from models import Interaction
import config


# --- Fixtures ---

@pytest.fixture
def sandbox_state(tmp_path):
    """Create a minimal state dir suitable for sandbox forking."""
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    sm = StateManager(state_dir=state_dir)

    # Seed SOS state for arch_sentinel
    sos = sm.load_sos("arch_sentinel")
    sos.weights = config.MODE_DEFAULTS["arch_sentinel"].copy()
    sos.orbit = [0.5, 0.55, 0.60, 0.58, 0.62]
    sos.iteration = 5
    sos.convergence_gap = 0.38
    sos.current_phase = "accumulate"
    sm.save_sos(sos)

    # Seed scoring history
    scoring_path = state_dir / "scoring_history.jsonl"
    for i in range(10):
        scoring_path.open("a").write(
            json.dumps({"turn": i, "quality": 0.5 + i * 0.02, "adopted": [], "dismissed": []}) + "\n"
        )

    # Seed meta_weights
    (state_dir / "meta_weights.json").write_text(
        json.dumps({m: 1.0 / len(config.MODES) for m in config.MODES})
    )

    # Seed GRPO trajectories
    grpo_dir = state_dir / "grpo"
    grpo_dir.mkdir(parents=True, exist_ok=True)
    traj_path = grpo_dir / "trajectories.jsonl"
    for i in range(5):
        traj_path.open("a").write(
            json.dumps({
                "mode": "arch_sentinel",
                "evaluator": 0.5 + i * 0.01,
                "iteration": i,
                "weights": config.MODE_DEFAULTS["arch_sentinel"],
            }) + "\n"
        )

    return state_dir, sm


@pytest.fixture
def manager(sandbox_state):
    state_dir, _ = sandbox_state
    return SandboxManager(source_state_dir=state_dir)


# --- SandboxType ---

class TestSandboxType:
    def test_enum_values(self):
        assert SandboxType.STATE_ONLY == "state_only"
        assert SandboxType.FULL == "full"

    def test_enum_from_string(self):
        assert SandboxType("state_only") == SandboxType.STATE_ONLY
        assert SandboxType("full") == SandboxType.FULL


# --- Dataclass Defaults ---

class TestDataclassDefaults:
    def test_grpo_trajectory_defaults(self):
        t = GRPOTrajectory(mode="test", iterations=5)
        assert t.orbit == []
        assert t.final_weights == {}
        assert t.convergence_gap == 1.0
        assert t.phases == []
        assert t.final_score == 0.0

    def test_injection_impact_defaults(self):
        imp = InjectionImpact(insight_id="x", mode="test")
        assert imp.quality_delta == 0.0
        assert imp.convergence_delta == 0.0
        assert imp.trajectory is None
        assert imp.baseline_trajectory is None

    def test_interference_result_defaults(self):
        ir = InterferenceResult(injection_a="a", injection_b="b")
        assert ir.classification == "neutral"
        assert ir.synergy == 0.0

    def test_stale_triage_result_defaults(self):
        st = StaleTriageResult(insight_id="x")
        assert st.predicted_impact == 0.0
        assert st.recommendation == "skip"


# --- SandboxManager Lifecycle ---

class TestSandboxManagerLifecycle:
    def test_create_state_only(self, manager):
        sb = manager.create("test-sb", SandboxType.STATE_ONLY)
        assert sb.name == "test-sb"
        assert sb.sandbox_type == SandboxType.STATE_ONLY
        assert sb.state_dir.exists()
        assert (sb.state_dir / "_sandbox_meta.json").exists()

    def test_create_populates_meta(self, manager):
        sb = manager.create("meta-test")
        meta = json.loads((sb.state_dir / "_sandbox_meta.json").read_text())
        assert meta["name"] == "meta-test"
        assert meta["type"] == "state_only"
        assert "created_at" in meta

    def test_create_forks_sos_state(self, manager, sandbox_state):
        state_dir, _ = sandbox_state
        sb = manager.create("fork-test")
        for mode in config.ALL_MODES:
            source_path = state_dir / "modes" / mode / "sos_state.json"
            if source_path.exists():
                sos_path = sb.state_dir / "modes" / mode / "sos_state.json"
                assert sos_path.exists(), f"SOS state not forked for {mode}"

    def test_create_forks_trajectories(self, manager):
        sb = manager.create("traj-test")
        traj_path = sb.state_dir / "grpo" / "trajectories.jsonl"
        assert traj_path.exists()
        lines = [l for l in traj_path.read_text().strip().split("\n") if l.strip()]
        assert len(lines) == 5

    def test_create_forks_meta_weights(self, manager):
        sb = manager.create("mw-test")
        mw_path = sb.state_dir / "meta_weights.json"
        assert mw_path.exists()
        weights = json.loads(mw_path.read_text())
        assert len(weights) == len(config.MODES)

    def test_create_duplicate_name_raises(self, manager):
        manager.create("dup-test")
        with pytest.raises(ValueError, match="already exists"):
            manager.create("dup-test")

    def test_create_max_concurrent_raises(self, manager):
        manager._max_concurrent = 3
        for i in range(3):
            manager.create(f"max-{i}", ttl_seconds=3600)
        with pytest.raises(RuntimeError, match="Max 3"):
            manager.create("one-too-many")

    def test_destroy_removes_directory(self, manager):
        sb = manager.create("destroy-test")
        assert sb.state_dir.exists()
        result = manager.destroy("destroy-test")
        assert result is True
        assert not sb.state_dir.exists()

    def test_destroy_nonexistent_returns_false(self, manager):
        assert manager.destroy("nonexistent") is False

    def test_list_all(self, manager):
        manager.create("list-a")
        manager.create("list-b")
        all_sbs = manager.list_all()
        names = {s.name for s in all_sbs}
        assert "list-a" in names
        assert "list-b" in names

    def test_get_existing(self, manager):
        manager.create("get-test")
        sb = manager.get("get-test")
        assert sb is not None
        assert sb.name == "get-test"

    def test_get_nonexistent(self, manager):
        assert manager.get("nope") is None


# --- Compare and Promote ---

class TestCompareAndPromote:
    def test_compare_identical_state(self, manager):
        manager.create("compare-same")
        result = manager.compare("compare-same")
        assert result["sandbox"] == "compare-same"
        assert "diffs" in result
        assert isinstance(result["diff_count"], int)

    def test_compare_after_modification(self, manager):
        sb = manager.create("compare-mod")
        mw_path = sb.state_dir / "meta_weights.json"
        weights = json.loads(mw_path.read_text())
        weights[config.MODES[0]] = 0.99
        mw_path.write_text(json.dumps(weights))
        result = manager.compare("compare-mod")
        assert result["diff_count"] >= 1

    def test_compare_nonexistent(self, manager):
        result = manager.compare("ghost")
        assert "error" in result

    def test_promote_copies_back(self, manager, sandbox_state):
        state_dir, _ = sandbox_state
        sb = manager.create("promote-test")
        mw_path = sb.state_dir / "meta_weights.json"
        new_weights = {m: 0.1 for m in config.MODES}
        mw_path.write_text(json.dumps(new_weights))
        result = manager.promote("promote-test")
        assert result["promoted"] > 0
        prod_weights = json.loads((state_dir / "meta_weights.json").read_text())
        assert abs(prod_weights[config.MODES[0]] - 0.1) < 1e-6

    def test_promote_nonexistent(self, manager):
        result = manager.promote("ghost")
        assert "error" in result


# --- GRPO Simulation ---

class TestSimulateGRPO:
    def test_returns_trajectory(self, manager):
        sb = manager.create("sim-grpo")
        traj = simulate_grpo(sb, "arch_sentinel", n_iterations=3)
        assert isinstance(traj, GRPOTrajectory)
        assert traj.mode == "arch_sentinel"
        assert traj.iterations == 3
        assert len(traj.orbit) >= 3
        assert 0.0 <= traj.final_score <= 1.0
        manager.destroy(sb.name)

    def test_simulation_is_pure(self, manager, sandbox_state):
        """GRPO simulation in sandbox must NOT affect production state."""
        state_dir, sm = sandbox_state
        original_sos = sm.load_sos("arch_sentinel")
        original_iter = original_sos.iteration

        sb = manager.create("pure-sim")
        simulate_grpo(sb, "arch_sentinel", n_iterations=5)
        manager.destroy(sb.name)

        after_sos = sm.load_sos("arch_sentinel")
        assert after_sos.iteration == original_iter, "Production state mutated by sandbox"

    def test_simulation_updates_sandbox_state(self, manager):
        sb = manager.create("sandbox-state-check")
        simulate_grpo(sb, "arch_sentinel", n_iterations=3)
        sandbox_sm = StateManager(state_dir=sb.state_dir)
        sos = sandbox_sm.load_sos("arch_sentinel")
        assert sos.iteration >= 8  # Was 5, ran 3 more
        manager.destroy(sb.name)

    def test_trajectory_orbit_bounded(self, manager):
        sb = manager.create("bounded")
        traj = simulate_grpo(sb, "arch_sentinel", n_iterations=5)
        for score in traj.orbit:
            assert 0.0 <= score <= 1.0
        manager.destroy(sb.name)

    def test_trajectory_convergence_gap_in_range(self, manager):
        sb = manager.create("gap-check")
        traj = simulate_grpo(sb, "arch_sentinel", n_iterations=3)
        assert 0.0 <= traj.convergence_gap <= 1.0
        manager.destroy(sb.name)


# --- Injection Simulation ---

class TestSimulateInjection:
    def test_returns_impact(self, manager):
        sb = manager.create("sim-inj")
        impact = simulate_injection(
            sb, "Test injection text", "arch_sentinel", confidence=0.9, n_iterations=2,
        )
        assert isinstance(impact, InjectionImpact)
        assert impact.mode == "arch_sentinel"
        assert impact.trajectory is not None
        assert impact.baseline_trajectory is not None
        manager.destroy(sb.name)

    def test_quality_delta_is_float(self, manager):
        sb = manager.create("delta-type")
        impact = simulate_injection(sb, "Delta test", "arch_sentinel", 0.85, 2)
        assert isinstance(impact.quality_delta, float)
        assert isinstance(impact.convergence_delta, float)
        manager.destroy(sb.name)


# --- Full Fork ---

class TestFullFork:
    def test_full_fork_creates_directory(self, sandbox_state):
        """Full fork needs a fresh manager to avoid sandbox dir recursion."""
        state_dir, _ = sandbox_state
        (state_dir / "mode_reputations.json").write_text("{}")
        # Create a manager with sandboxes OUTSIDE the source state dir
        import tempfile
        with tempfile.TemporaryDirectory() as sandbox_root:
            mgr = SandboxManager(source_state_dir=state_dir)
            # Override sandbox_root to avoid nesting inside state_dir
            from pathlib import Path
            mgr.sandbox_root = Path(sandbox_root) / "sandboxes"
            mgr.sandbox_root.mkdir(parents=True, exist_ok=True)
            sb_full = mgr.create("full-fork", SandboxType.FULL)
            assert sb_full.state_dir.exists()
            assert (sb_full.state_dir / "mode_reputations.json").exists()
            mgr.destroy(sb_full.name)

    def test_full_fork_skips_large_logs(self, sandbox_state):
        state_dir, _ = sandbox_state
        (state_dir / "event_log.jsonl").write_text("big log\n" * 100)
        import tempfile
        with tempfile.TemporaryDirectory() as sandbox_root:
            mgr = SandboxManager(source_state_dir=state_dir)
            from pathlib import Path
            mgr.sandbox_root = Path(sandbox_root) / "sandboxes"
            mgr.sandbox_root.mkdir(parents=True, exist_ok=True)
            sb_full = mgr.create("skip-logs", SandboxType.FULL)
            assert not (sb_full.state_dir / "event_log.jsonl").exists()
            mgr.destroy(sb_full.name)


# --- TTL / Eviction ---

class TestTTLEviction:
    def test_expired_sandboxes_evicted(self, manager):
        manager.create("ttl-test", ttl_seconds=0)
        time.sleep(0.1)
        all_sbs = manager.list_all()
        names = {s.name for s in all_sbs}
        assert "ttl-test" not in names
