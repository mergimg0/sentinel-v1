"""Sandbox Engine — state forking, GRPO simulation, injection simulation.

The sandbox is a first-class daemon subsystem that enables:
- Counterfactual analysis ("what if we applied this change?")
- Batch gradient estimation for GRPO (100x effective batch size)
- A/B testing between competing proposals
- Stale pileup triage with quantified impact
- Dream state simulations during sleep cycles

Two sandbox types:
- STATE_ONLY: Copies GRPO state files only (~100KB). Fast. For GRPO sim.
- FULL: Copies state + creates git worktree. For worker verification.

SOS framing: The sandbox simulates SOS instances. Simulated orbits are
valid predictions of real orbits IFF the evaluator is deterministic for
the same input. Simulation fidelity = correlation(predicted_orbit, actual_orbit).
"""

from __future__ import annotations

import json
import logging
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Optional

import config
from grpo_utils import normalize_weights  # noqa: F401 — available for sandbox consumers

logger = logging.getLogger("sentinel")


class SandboxType(str, Enum):
    STATE_ONLY = "state_only"  # GRPO state files only (~100KB)
    FULL = "full"              # State + code worktree (~3MB+)


@dataclass
class SandboxInstance:
    """A forked copy of Sentinel state for counterfactual simulation."""
    name: str
    sandbox_type: SandboxType
    state_dir: Path
    source_state_dir: Path
    created_at: str = ""
    ttl_seconds: int = 3600  # Auto-destroy after 1 hour
    worktree_path: Optional[Path] = None  # Only for FULL sandboxes


@dataclass
class GRPOTrajectory:
    """Result of a simulated GRPO trajectory."""
    mode: str
    iterations: int
    orbit: list[float] = field(default_factory=list)
    final_weights: dict[str, float] = field(default_factory=dict)
    convergence_gap: float = 1.0
    phases: list[str] = field(default_factory=list)
    final_score: float = 0.0


@dataclass
class InjectionImpact:
    """Result of simulating an injection's effect on GRPO."""
    insight_id: str
    mode: str
    quality_delta: float = 0.0  # positive = improvement
    convergence_delta: float = 0.0
    trajectory: Optional[GRPOTrajectory] = None
    baseline_trajectory: Optional[GRPOTrajectory] = None


@dataclass
class InterferenceResult:
    """Result of pairwise injection interference test."""
    injection_a: str
    injection_b: str
    classification: str = "neutral"  # constructive, destructive, neutral
    delta_a_only: float = 0.0
    delta_b_only: float = 0.0
    delta_both: float = 0.0
    synergy: float = 0.0  # delta_both - (delta_a_only + delta_b_only)


@dataclass
class StaleTriageResult:
    """Result of sandbox-based stale pileup triage."""
    insight_id: str
    predicted_impact: float = 0.0
    trajectory: Optional[GRPOTrajectory] = None
    recommendation: str = "skip"  # resurrect, skip, archive


# Files needed for state-only sandbox (GRPO simulation)
_STATE_ONLY_FILES = [
    "meta_weights.json",
    "scoring_history.jsonl",
    "pending_injections.jsonl",
    "session_context.json",
    "session_signal.json",
]

# Per-mode files needed for GRPO simulation
_MODE_FILES = [
    "sos_state.json",
    "context_library.jsonl",
]


class SandboxManager:
    """Manages sandbox lifecycle: create, simulate, compare, promote, destroy."""

    def __init__(self, source_state_dir: Path | None = None):
        self.source_state_dir = source_state_dir or config.STATE_DIR
        self.sandbox_root = self.source_state_dir / "sandboxes"
        self.sandbox_root.mkdir(parents=True, exist_ok=True)
        self._instances: dict[str, SandboxInstance] = {}
        self._max_concurrent = 10
        self._load_existing()

    def _load_existing(self) -> None:
        """Discover existing sandbox directories."""
        if not self.sandbox_root.exists():
            return
        for d in self.sandbox_root.iterdir():
            if d.is_dir() and (d / "_sandbox_meta.json").exists():
                try:
                    meta = json.loads((d / "_sandbox_meta.json").read_text())
                    inst = SandboxInstance(
                        name=meta["name"],
                        sandbox_type=SandboxType(meta.get("type", "state_only")),
                        state_dir=d,
                        source_state_dir=Path(meta.get("source", str(self.source_state_dir))),
                        created_at=meta.get("created_at", ""),
                        ttl_seconds=meta.get("ttl_seconds", 3600),
                    )
                    self._instances[inst.name] = inst
                except (json.JSONDecodeError, KeyError):
                    pass

    def create(
        self,
        name: str,
        sandbox_type: SandboxType = SandboxType.STATE_ONLY,
        source_project: str = "",
        ttl_seconds: int = 3600,
    ) -> SandboxInstance:
        """Create a new sandbox by forking state."""
        if name in self._instances:
            raise ValueError(f"Sandbox '{name}' already exists")
        if len(self._instances) >= self._max_concurrent:
            self._evict_expired()
            if len(self._instances) >= self._max_concurrent:
                raise RuntimeError(f"Max {self._max_concurrent} concurrent sandboxes")

        # Resolve source state dir (per-project or global)
        source = self.source_state_dir
        if source_project:
            project_path = config.match_project(source_project, config.load_registry_validated())
            if project_path:
                source = config.project_state_dir(project_path)

        sandbox_dir = self.sandbox_root / name
        sandbox_dir.mkdir(parents=True, exist_ok=True)

        now = datetime.now(timezone.utc).isoformat()

        if sandbox_type == SandboxType.STATE_ONLY:
            self._fork_state_only(source, sandbox_dir)
        else:
            self._fork_full(source, sandbox_dir)

        # Write sandbox metadata
        meta = {
            "name": name,
            "type": sandbox_type.value,
            "source": str(source),
            "created_at": now,
            "ttl_seconds": ttl_seconds,
        }
        (sandbox_dir / "_sandbox_meta.json").write_text(json.dumps(meta, indent=2))

        inst = SandboxInstance(
            name=name,
            sandbox_type=sandbox_type,
            state_dir=sandbox_dir,
            source_state_dir=source,
            created_at=now,
            ttl_seconds=ttl_seconds,
        )
        self._instances[name] = inst
        logger.info("Sandbox created: %s (type=%s, source=%s)", name, sandbox_type.value, source)
        return inst

    def _fork_state_only(self, source: Path, dest: Path) -> None:
        """Copy only GRPO-relevant state files (copy-on-write optimization)."""
        # Top-level state files
        for fname in _STATE_ONLY_FILES:
            src = source / fname
            if src.exists():
                shutil.copy2(src, dest / fname)

        # Per-mode SOS state
        modes_dir = dest / "modes"
        for mode in config.ALL_MODES:
            mode_dir = modes_dir / mode
            mode_dir.mkdir(parents=True, exist_ok=True)
            for fname in _MODE_FILES:
                src = source / "modes" / mode / fname
                if src.exists():
                    shutil.copy2(src, dest / "modes" / mode / fname)

        # GRPO trajectory history
        grpo_dir = dest / "grpo"
        grpo_dir.mkdir(parents=True, exist_ok=True)
        src_traj = source / "grpo" / "trajectories.jsonl"
        if src_traj.exists():
            shutil.copy2(src_traj, grpo_dir / "trajectories.jsonl")

    def _fork_full(self, source: Path, dest: Path) -> None:
        """Full state copy (for worker verification sandboxes)."""
        # Copy everything except large append-only logs
        skip_patterns = {"event_log.jsonl", "stale_pileup.jsonl", "meta_autoresearch_log.jsonl"}
        for item in source.rglob("*"):
            if item.is_file() and item.name not in skip_patterns:
                rel = item.relative_to(source)
                target = dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target)

    def get(self, name: str) -> SandboxInstance | None:
        """Get a sandbox by name."""
        return self._instances.get(name)

    def list_all(self) -> list[SandboxInstance]:
        """List all active sandboxes."""
        self._evict_expired()
        return list(self._instances.values())

    def destroy(self, name: str) -> bool:
        """Destroy a sandbox and clean up its state."""
        inst = self._instances.pop(name, None)
        if inst and inst.state_dir.exists():
            shutil.rmtree(inst.state_dir, ignore_errors=True)
            logger.info("Sandbox destroyed: %s", name)
            return True
        return False

    def compare(self, name: str) -> dict:
        """Compare sandbox state against its source (production)."""
        inst = self._instances.get(name)
        if not inst:
            return {"error": f"Sandbox '{name}' not found"}

        diffs: dict[str, dict] = {}

        # Compare meta_weights
        for fname in ["meta_weights.json"]:
            sandbox_path = inst.state_dir / fname
            source_path = inst.source_state_dir / fname
            if sandbox_path.exists() and source_path.exists():
                try:
                    sandbox_data = json.loads(sandbox_path.read_text())
                    source_data = json.loads(source_path.read_text())
                    if sandbox_data != source_data:
                        diffs[fname] = {"sandbox": sandbox_data, "source": source_data}
                except json.JSONDecodeError:
                    pass

        # Compare per-mode SOS state
        for mode in config.MODES:
            fname = f"modes/{mode}/sos_state.json"
            sandbox_path = inst.state_dir / fname
            source_path = inst.source_state_dir / fname
            if sandbox_path.exists() and source_path.exists():
                try:
                    s = json.loads(sandbox_path.read_text())
                    p = json.loads(source_path.read_text())
                    if s.get("weights") != p.get("weights") or s.get("convergence_gap") != p.get("convergence_gap"):
                        diffs[fname] = {
                            "sandbox_weights": s.get("weights", {}),
                            "source_weights": p.get("weights", {}),
                            "sandbox_gap": s.get("convergence_gap"),
                            "source_gap": p.get("convergence_gap"),
                        }
                except json.JSONDecodeError:
                    pass

        return {"sandbox": name, "diffs": diffs, "diff_count": len(diffs)}

    def promote(self, name: str) -> dict:
        """Apply sandbox state to production (source). Dangerous — use with caution."""
        inst = self._instances.get(name)
        if not inst:
            return {"error": f"Sandbox '{name}' not found"}

        promoted_files = []
        for fname in _STATE_ONLY_FILES + ["grpo/trajectories.jsonl"]:
            sandbox_path = inst.state_dir / fname
            source_path = inst.source_state_dir / fname
            if sandbox_path.exists():
                source_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sandbox_path, source_path)
                promoted_files.append(fname)

        for mode in config.MODES:
            for fname in _MODE_FILES:
                sandbox_path = inst.state_dir / "modes" / mode / fname
                source_path = inst.source_state_dir / "modes" / mode / fname
                if sandbox_path.exists():
                    shutil.copy2(sandbox_path, source_path)
                    promoted_files.append(f"modes/{mode}/{fname}")

        logger.info("Sandbox %s promoted: %d files", name, len(promoted_files))
        return {"promoted": len(promoted_files), "files": promoted_files}

    def _evict_expired(self) -> None:
        """Auto-destroy sandboxes past their TTL."""
        now = time.time()
        expired = []
        for name, inst in self._instances.items():
            if inst.created_at:
                try:
                    created = datetime.fromisoformat(inst.created_at.replace("Z", "+00:00"))
                    age = now - created.timestamp()
                    if age > inst.ttl_seconds:
                        expired.append(name)
                except (ValueError, TypeError):
                    pass
        for name in expired:
            self.destroy(name)


# --- GRPO Simulation ---

def simulate_grpo(
    sandbox: SandboxInstance,
    mode: str,
    n_iterations: int = 10,
    interactions: list | None = None,
) -> GRPOTrajectory:
    """Run GRPO simulation against forked sandbox state.

    Pure — no side effects on production. Uses sandbox's SOS state
    and scoring history to simulate n_iterations of GRPO updates.
    """
    from state import StateManager
    from grpo import SentinelGRPO

    sm = StateManager(state_dir=sandbox.state_dir)
    grpo = SentinelGRPO(state_manager=sm)

    sos = sm.load_sos(mode)
    trajectory = GRPOTrajectory(
        mode=mode,
        iterations=n_iterations,
        orbit=list(sos.orbit[-5:]) if sos.orbit else [],
        final_weights=dict(sos.weights),
        convergence_gap=sos.convergence_gap,
    )

    # If no interactions provided, synthesize from scoring history
    if interactions is None:
        from models import Interaction
        scoring = sm.read_scoring_history(n=20)
        interactions = []
        for entry in scoring:
            inter = Interaction(
                turn=entry.get("turn", 0),
                response_quality=entry.get("quality", 0.5),
                user_correction=entry.get("correction", False),
                task_completed=entry.get("completed", False),
            )
            interactions.append(inter)

    # Run simulated GRPO iterations
    for _ in range(n_iterations):
        grpo.tune(mode, interactions)
        sos = sm.load_sos(mode)
        trajectory.orbit.append(sos.orbit[-1] if sos.orbit else 0.5)
        trajectory.phases.append(sos.current_phase)
        trajectory.final_weights = dict(sos.weights)
        trajectory.convergence_gap = sos.convergence_gap

    trajectory.final_score = trajectory.orbit[-1] if trajectory.orbit else 0.5
    return trajectory


def simulate_injection(
    sandbox: SandboxInstance,
    injection_text: str,
    injection_mode: str,
    confidence: float = 0.9,
    n_iterations: int = 5,
) -> InjectionImpact:
    """Simulate injection impact: fork → inject → simulate GRPO → measure delta."""
    from state import StateManager
    from models import Insight

    sm = StateManager(state_dir=sandbox.state_dir)

    # Baseline: simulate without injection
    baseline = simulate_grpo(sandbox, injection_mode, n_iterations)

    # Inject into sandbox state
    insight = Insight(
        insight_id=f"sim-{int(time.time())}",
        mode=injection_mode,
        injectable_text=injection_text,
        confidence=confidence,
        status="approved",
    )
    sm.queue_injection(insight)

    # Simulate with injection present
    with_injection = simulate_grpo(sandbox, injection_mode, n_iterations)

    quality_delta = with_injection.final_score - baseline.final_score
    convergence_delta = baseline.convergence_gap - with_injection.convergence_gap

    return InjectionImpact(
        insight_id=insight.insight_id,
        mode=injection_mode,
        quality_delta=quality_delta,
        convergence_delta=convergence_delta,
        trajectory=with_injection,
        baseline_trajectory=baseline,
    )


def simulate_interference(
    manager: SandboxManager,
    source_project: str,
    injection_a: dict,
    injection_b: dict,
    n_iterations: int = 5,
) -> InterferenceResult:
    """Behavioral interference detection via sandbox A/B/AB testing.

    Replaces the broken _cosine_similarity() in meta_grpo.py which
    returns 1.0 for disjoint weight keys.
    """
    ts = int(time.time())

    # Sandbox A: injection A only
    sb_a = manager.create(f"interference-a-{ts}", source_project=source_project, ttl_seconds=300)
    impact_a = simulate_injection(
        sb_a, injection_a["text"], injection_a["mode"],
        injection_a.get("confidence", 0.9), n_iterations,
    )

    # Sandbox B: injection B only
    sb_b = manager.create(f"interference-b-{ts}", source_project=source_project, ttl_seconds=300)
    impact_b = simulate_injection(
        sb_b, injection_b["text"], injection_b["mode"],
        injection_b.get("confidence", 0.9), n_iterations,
    )

    # Sandbox AB: both injections
    sb_ab = manager.create(f"interference-ab-{ts}", source_project=source_project, ttl_seconds=300)
    from state import StateManager
    from models import Insight
    sm = StateManager(state_dir=sb_ab.state_dir)
    for inj in [injection_a, injection_b]:
        sm.queue_injection(Insight(
            insight_id=f"sim-{inj['mode']}-{ts}",
            mode=inj["mode"],
            injectable_text=inj["text"],
            confidence=inj.get("confidence", 0.9),
            status="approved",
        ))
    # Use the first injection's mode for trajectory measurement
    combined = simulate_grpo(sb_ab, injection_a["mode"], n_iterations)

    delta_a = impact_a.quality_delta
    delta_b = impact_b.quality_delta
    delta_ab = combined.final_score - impact_a.baseline_trajectory.final_score if impact_a.baseline_trajectory else 0
    synergy = delta_ab - (delta_a + delta_b)

    # Classify
    if synergy > 0.05:
        classification = "constructive"
    elif synergy < -0.05:
        classification = "destructive"
    else:
        classification = "neutral"

    # Cleanup
    manager.destroy(sb_a.name)
    manager.destroy(sb_b.name)
    manager.destroy(sb_ab.name)

    return InterferenceResult(
        injection_a=injection_a.get("insight_id", "a"),
        injection_b=injection_b.get("insight_id", "b"),
        classification=classification,
        delta_a_only=delta_a,
        delta_b_only=delta_b,
        delta_both=delta_ab,
        synergy=synergy,
    )


# --- Stale Triage ---

def triage_stale_batch(
    manager: SandboxManager,
    source_project: str,
    top_n: int = 10,
    n_iterations: int = 5,
) -> list[StaleTriageResult]:
    """Triage top-N stale pileup entries via sandbox simulation."""
    from state import StateManager

    # Resolve source state
    project_path = config.match_project(source_project, config.load_registry_validated())
    if not project_path:
        return []
    source_dir = config.project_state_dir(project_path)
    sm = StateManager(state_dir=source_dir)
    stale = sm.read_stale_pileup()

    # Sort by confidence, take top N
    stale.sort(key=lambda e: e.get("confidence", 0), reverse=True)
    candidates = stale[:top_n]

    results = []
    for entry in candidates:
        iid = entry.get("insight_id", "unknown")
        mode = entry.get("mode", "prompt_forge")
        text = entry.get("injectable_text", "")
        confidence = entry.get("confidence", 0.5)

        if not text:
            results.append(StaleTriageResult(insight_id=iid, recommendation="archive"))
            continue

        try:
            sb = manager.create(f"triage-{iid[:20]}-{int(time.time())}", source_project=source_project, ttl_seconds=600)
            impact = simulate_injection(sb, text, mode, confidence, n_iterations)
            manager.destroy(sb.name)

            if impact.quality_delta > 0.05:
                recommendation = "resurrect"
            elif impact.quality_delta < -0.05:
                recommendation = "archive"
            else:
                recommendation = "skip"

            results.append(StaleTriageResult(
                insight_id=iid,
                predicted_impact=impact.quality_delta,
                trajectory=impact.trajectory,
                recommendation=recommendation,
            ))
        except Exception as e:
            logger.warning("Stale triage failed for %s: %s", iid, e)
            results.append(StaleTriageResult(insight_id=iid, recommendation="skip"))

    results.sort(key=lambda r: r.predicted_impact, reverse=True)
    return results
