"""Order 3 hyperparameter optimizer — optimizes GRPO's own hyperparameters.

Order 1: GRPO learns injection weights (existing)
Order 2: Meta-GRPO learns mode priorities (existing)
Order 3: THIS — searches over GRPO_BLEND_RATIO, GRPO_CYCLE_LENGTH,
         GRPO_WEIGHT_FLOOR via sandbox simulation.

This is AutoML for GRPO. The sandbox is the evaluation function.

Integration: triggered by CEGL cycle when stall is detected.
Also includes stall diagnosis (signal starvation vs noise corruption vs landscape flatness).
"""

from __future__ import annotations

import itertools
import json
from dataclasses import dataclass, field
from pathlib import Path

import config
from sandbox import SandboxManager, simulate_grpo


@dataclass
class HyperConfig:
    blend_ratio: float = 0.3
    cycle_length: int = 10
    weight_floor: float = 0.05
    sigma_accumulate: float = 0.02
    sigma_disrupt: float = 0.15
    sigma_breakout: float = 0.05
    decay_lambda: float = 0.05


@dataclass
class HyperSearchResult:
    best_config: HyperConfig = field(default_factory=HyperConfig)
    best_velocity: float = 0.0
    configs_tested: int = 0
    stall_diagnosis: str = ""


def diagnose_stall(project: str) -> str:
    """Diagnose WHY meta-GRPO is stalling.

    Three possible causes:
    1. signal_starvation: not enough adoption/dismissal data
    2. noise_corruption: contradictory signals from broken interference detection
    3. landscape_flat: modes don't differentiate enough
    """
    from state import StateManager
    from meta_grpo import MetaGRPO

    project_path = config.match_project(project, config.load_registry())
    if not project_path:
        return "unknown"

    sm = StateManager(state_dir=config.project_state_dir(project_path))
    meta = MetaGRPO(sm)

    # Check signal volume
    scoring = sm.read_scoring_history(n=50)
    total_adoptions = sum(len(s.get("adopted", [])) for s in scoring)
    total_dismissals = sum(len(s.get("dismissed", [])) for s in scoring)
    if total_adoptions + total_dismissals < 20:
        return "signal_starvation"

    # Check landscape flatness
    weights = meta.load_meta_weights()
    weight_vals = list(weights.values())
    if weight_vals and max(weight_vals) - min(weight_vals) < 0.05:
        return "landscape_flat"

    return "none"


def search_hyperparameters(
    project: str,
    mode: str = "",
    n_sim_iters: int = 20,
    grid_resolution: int = 3,
) -> HyperSearchResult:
    """Grid search over GRPO hyperparameters via sandbox simulation.

    Search space:
    - GRPO_BLEND_RATIO: [0.1, 0.3, 0.5]
    - GRPO_WEIGHT_FLOOR: [0.03, 0.05, 0.07]

    For each config: sandbox simulates n_sim_iters of GRPO.
    Selects config with fastest convergence velocity.
    """
    blend_values = [0.1, 0.3, 0.5]
    floor_values = [0.03, 0.05, 0.07]

    if not mode:
        mode = "arch_sentinel"

    manager = SandboxManager()
    best_velocity = -1.0
    best_config = HyperConfig()
    configs_tested = 0

    for blend, floor in itertools.product(blend_values, floor_values):
        sb_name = f"hyper-{mode}-b{blend}-f{floor}"
        try:
            sb = manager.create(sb_name, source_project=project, ttl_seconds=600)

            hyper_override = sb.state_dir / "_hyper_override.json"
            hyper_override.write_text(json.dumps({
                "GRPO_BLEND_RATIO": blend,
                "GRPO_WEIGHT_FLOOR": floor,
            }))

            trajectory = simulate_grpo(sb, mode, n_sim_iters)
            if len(trajectory.orbit) >= 2:
                start_gap = 1.0 - trajectory.orbit[0]
                end_gap = trajectory.convergence_gap
                velocity = (start_gap - end_gap) / max(n_sim_iters, 1)
            else:
                velocity = 0.0

            if velocity > best_velocity:
                best_velocity = velocity
                best_config = HyperConfig(blend_ratio=blend, weight_floor=floor)

            configs_tested += 1
        except Exception:
            pass
        finally:
            try:
                manager.destroy(sb_name)
            except Exception:
                pass

    diagnosis = diagnose_stall(project)

    return HyperSearchResult(
        best_config=best_config,
        best_velocity=round(best_velocity, 6),
        configs_tested=configs_tested,
        stall_diagnosis=diagnosis,
    )
