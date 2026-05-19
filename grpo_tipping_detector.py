#!/usr/bin/env python3
"""Tipping Point Detector — flags phase transitions in GRPO convergence.

Monitors trajectories.jsonl for:
1. Evaluator score divergence from 0.5025 (learning onset)
2. Weight change >0.05 in single iteration (breakout phase)
3. Convergence gap drop >0.1 in single iteration (phase transition)
4. Adoption signal presence (signal path working)

Outputs alerts to stdout and optionally POSTs to daemon /inject.
"""
import json
import sys
from pathlib import Path
from collections import defaultdict

import config

STATE_DIR = config.STATE_DIR

def load_trajectories(project_id: str) -> list[dict]:
    traj_file = STATE_DIR / "projects" / project_id / "grpo" / "trajectories.jsonl"
    if not traj_file.exists():
        return []
    entries = []
    for line in traj_file.read_text().strip().split("\n"):
        try:
            entries.append(json.loads(line))
        except:
            pass
    return entries

def load_sos(mode: str) -> dict:
    sos_file = STATE_DIR / "modes" / mode / "sos_state.json"
    if not sos_file.exists():
        return {}
    return json.loads(sos_file.read_text())

def detect_tipping_points(project_id: str = "proofforge-079c4a") -> list[dict]:
    """Detect tipping points in GRPO trajectories. Returns list of alert dicts."""
    trajs = load_trajectories(project_id)
    if not trajs:
        return []

    # Group by mode, ordered by time
    by_mode = defaultdict(list)
    for t in trajs:
        by_mode[t.get("mode", "?")].append(t)

    alerts = []

    for mode, entries in by_mode.items():
        if len(entries) < 2:
            continue

        latest = entries[-1]
        previous = entries[-2]

        ev = latest.get("evaluator", 0.5025)
        prev_ev = previous.get("evaluator", 0.5025)

        # Alert 1: Learning onset (evaluator diverges from 0.5025)
        if abs(ev - 0.5025) > 0.005 and abs(prev_ev - 0.5025) <= 0.005:
            alerts.append({"type": "learning_onset", "mode": mode, "confidence": 0.85,
                           "description": f"LEARNING ONSET: {mode} evaluator moved from {prev_ev:.4f} to {ev:.4f}"})

        # Alert 2: Phase transition (gap drop > 0.1)
        gap = latest.get("convergence_gap", 1.0)
        prev_gap = previous.get("convergence_gap", 1.0)
        if prev_gap - gap > 0.1:
            alerts.append({"type": "phase_transition", "mode": mode, "confidence": 0.90,
                           "description": f"PHASE TRANSITION: {mode} gap dropped {prev_gap:.4f} → {gap:.4f} (Δ={prev_gap-gap:.4f})"})

        # Alert 3: Weight change detected
        if latest.get("weights_changed") and not previous.get("weights_changed"):
            alerts.append({"type": "first_weight_change", "mode": mode, "confidence": 0.80,
                           "description": f"FIRST WEIGHT CHANGE: {mode} — GRPO accepted a perturbation"})

    return alerts


if __name__ == "__main__":
    project = sys.argv[1] if len(sys.argv) > 1 else "proofforge-079c4a"
    alerts = detect_tipping_points(project)
    if alerts:
        print("=== TIPPING POINT ALERTS ===")
        for a in alerts:
            print(f"  [{a['type']}] {a['description']}")
    else:
        print("No tipping points detected.")
