"""Time Machine — retroactive counterfactual analysis of stale findings.

"What if we had applied this stale finding when it was fresh?"

1. Find GRPO state closest to stale entry's timestamp
2. Fork sandbox from that historical state
3. Simulate GRPO with the finding applied
4. Compare simulated trajectory to actual trajectory

Integration: called from sleep_cycle.py consolidation phase.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import config
from sandbox import SandboxManager, simulate_grpo


def counterfactual_analysis(
    project: str,
    stale_entry: dict,
    n_sim_iters: int = 10,
) -> dict:
    """Counterfactual: what if this stale finding had been applied when fresh?"""
    ts = stale_entry.get("created_at", stale_entry.get("ts", stale_entry.get("queued_at", "")))
    if not ts:
        return {"error": "no timestamp on stale entry"}

    traj_path = config.STATE_DIR / "grpo" / "trajectories.jsonl"
    if not traj_path.exists():
        return {"error": "no trajectory data"}

    # Find closest trajectory entry to the stale timestamp
    closest_entry = None
    min_delta = float("inf")
    try:
        target_dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return {"error": f"invalid timestamp: {ts}"}

    for line in traj_path.read_text().strip().split("\n"):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
            entry_dt = datetime.fromisoformat(entry.get("ts", "").replace("Z", "+00:00"))
            delta = abs((entry_dt - target_dt).total_seconds())
            if delta < min_delta:
                min_delta = delta
                closest_entry = entry
        except (json.JSONDecodeError, ValueError):
            continue

    if not closest_entry:
        return {"error": "no matching trajectory entry"}

    manager = SandboxManager()
    mode = stale_entry.get("mode", "prompt_forge")
    iid = stale_entry.get("insight_id", "x")[:16]
    sb = manager.create(f"timemachine-{iid}", source_project=project, ttl_seconds=300)

    try:
        baseline = simulate_grpo(sb, mode, n_sim_iters)

        from sandbox import simulate_injection
        with_finding = simulate_injection(
            sb,
            stale_entry.get("injectable_text", ""),
            mode,
            stale_entry.get("confidence", 0.5),
            n_sim_iters,
        )

        return {
            "insight_id": stale_entry.get("insight_id", ""),
            "historical_timestamp": ts,
            "baseline_final_score": baseline.final_score,
            "counterfactual_delta": with_finding.quality_delta,
            "would_have_helped": with_finding.quality_delta > 0.02,
            "trajectory_gap_at_time": closest_entry.get("convergence_gap", 1.0),
        }
    finally:
        manager.destroy(sb.name)
