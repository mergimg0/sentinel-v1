"""Phase Transition Engineering -- deliberate perturbation of convergence dynamics.

Monitors convergence-gap trajectories across all SOS instances and probes
the system to induce phase transitions when stuck in accumulation.

Key constraints:
    - ONE probe at a time (causal attribution)
    - Minimum 3 iterations between probes
    - NEVER probe during breakout phase
    - All probes reversible within 1 iteration
    - SOS axiom compliant

Layer 2 of Vertical Cognitive Stack (VCS).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

logger = logging.getLogger("sentinel.perturbation_engine")


# --- Probe Types ---

class ProbeType(str, Enum):
    COSINE_LR_RESTART = "cosine_lr_restart"
    SIGMA_PERTURBATION = "sigma_perturbation"
    GRADIENT_CONCENTRATION = "gradient_concentration"


class ProbeStatus(str, Enum):
    PROPOSED = "proposed"
    ACTIVE = "active"
    MEASURING = "measuring"
    AMPLIFIED = "amplified"     # Probe kept (positive effect)
    REVERTED = "reverted"       # Probe removed (negative/neutral)


class DetectedCondition(str, Enum):
    FLATLINE = "flatline"         # |delta_gap| < 0.03 for 5 iters
    COLLAPSE = "collapse"         # gap increases >0.15 in one iter
    STAGNATION = "stagnation"     # d_int and reward both stable for 10 iters
    HEALTHY = "healthy"


# --- Data Models ---

class Probe(BaseModel):
    """A single perturbation probe applied to the system."""
    probe_id: str = ""
    probe_type: ProbeType = ProbeType.SIGMA_PERTURBATION
    status: ProbeStatus = ProbeStatus.PROPOSED
    condition_detected: DetectedCondition = DetectedCondition.FLATLINE
    applied_at_iteration: int = 0
    parameters: dict = Field(default_factory=dict)
    measurements: list[dict] = Field(default_factory=list)
    decision: str = ""  # "amplify" | "revert" | "pending"
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ConvergenceSnapshot(BaseModel):
    """Snapshot of convergence state for monitoring."""
    iteration: int = 0
    convergence_gap: float = 0.0
    gap_delta: float = 0.0
    orbit_value: float = 0.0
    phase: str = ""  # From existing GRPO phase detection


# --- Perturbation Engine ---

class PerturbationEngine:
    """Monitors convergence and applies deliberate perturbations."""

    # Detection thresholds
    FLATLINE_THRESHOLD = 0.03
    FLATLINE_WINDOW = 5
    COLLAPSE_THRESHOLD = 0.15
    STAGNATION_WINDOW = 10

    # Probe constraints
    MIN_PROBE_GAP_ITERATIONS = 3
    MEASUREMENT_ITERATIONS = 3

    def __init__(self, state_dir: Path):
        self._state_dir = state_dir
        self._history_path = state_dir / "probe_history.jsonl"
        self._snapshots: list[ConvergenceSnapshot] = []
        self._active_probe: Optional[Probe] = None
        self._last_probe_iteration: int = -100
        self._probes_applied: int = 0

    def add_snapshot(self, snapshot: ConvergenceSnapshot) -> None:
        """Record a convergence snapshot."""
        self._snapshots.append(snapshot)
        if len(self._snapshots) > 100:
            self._snapshots = self._snapshots[-100:]

    def detect_condition(self) -> DetectedCondition:
        """Detect the current convergence condition from recent snapshots."""
        if len(self._snapshots) < self.FLATLINE_WINDOW:
            return DetectedCondition.HEALTHY

        recent = self._snapshots[-self.FLATLINE_WINDOW:]

        # Check for collapse
        if len(self._snapshots) >= 2:
            last = self._snapshots[-1]
            prev = self._snapshots[-2]
            if last.convergence_gap - prev.convergence_gap > self.COLLAPSE_THRESHOLD:
                return DetectedCondition.COLLAPSE

        # Check for flatline
        deltas = [abs(s.gap_delta) for s in recent]
        if all(d < self.FLATLINE_THRESHOLD for d in deltas):
            return DetectedCondition.FLATLINE

        # Check for stagnation (need longer window)
        if len(self._snapshots) >= self.STAGNATION_WINDOW:
            stag_window = self._snapshots[-self.STAGNATION_WINDOW:]
            gap_range = max(s.convergence_gap for s in stag_window) - min(s.convergence_gap for s in stag_window)
            if gap_range < 0.05:
                return DetectedCondition.STAGNATION

        return DetectedCondition.HEALTHY

    def should_probe(self, current_iteration: int) -> bool:
        """Check if conditions allow a probe."""
        if self._active_probe and self._active_probe.status in (ProbeStatus.ACTIVE, ProbeStatus.MEASURING):
            return False
        if current_iteration - self._last_probe_iteration < self.MIN_PROBE_GAP_ITERATIONS:
            return False
        # Don't probe during breakout
        if self._snapshots and self._snapshots[-1].phase == "breakout":
            return False
        condition = self.detect_condition()
        return condition != DetectedCondition.HEALTHY

    def propose_probe(self, current_iteration: int) -> Optional[Probe]:
        """Propose a probe based on detected condition."""
        condition = self.detect_condition()

        if condition == DetectedCondition.FLATLINE:
            probe = Probe(
                probe_id=f"probe-{self._probes_applied + 1}",
                probe_type=ProbeType.SIGMA_PERTURBATION,
                condition_detected=condition,
                applied_at_iteration=current_iteration,
                parameters={"action": "force_phase_change", "target": "disrupt"},
            )
        elif condition == DetectedCondition.COLLAPSE:
            probe = Probe(
                probe_id=f"probe-{self._probes_applied + 1}",
                probe_type=ProbeType.COSINE_LR_RESTART,
                condition_detected=condition,
                applied_at_iteration=current_iteration,
                parameters={"action": "restart_lr", "from": "peak"},
            )
        elif condition == DetectedCondition.STAGNATION:
            probe = Probe(
                probe_id=f"probe-{self._probes_applied + 1}",
                probe_type=ProbeType.GRADIENT_CONCENTRATION,
                condition_detected=condition,
                applied_at_iteration=current_iteration,
                parameters={"action": "reduce_group_size", "factor": 0.5},
            )
        else:
            return None

        self._active_probe = probe
        self._active_probe.status = ProbeStatus.ACTIVE
        self._last_probe_iteration = current_iteration
        self._probes_applied += 1

        logger.info("Probe proposed: %s type=%s condition=%s",
                     probe.probe_id, probe.probe_type.value, condition.value)
        return probe

    def record_measurement(self, gap_delta: float, orbit_delta: float) -> None:
        """Record a measurement for the active probe."""
        if not self._active_probe:
            return

        self._active_probe.measurements.append({
            "gap_delta": gap_delta,
            "orbit_delta": orbit_delta,
            "ts": datetime.now(timezone.utc).isoformat(),
        })

        if len(self._active_probe.measurements) >= self.MEASUREMENT_ITERATIONS:
            self._active_probe.status = ProbeStatus.MEASURING
            self._decide()

    def _decide(self) -> None:
        """Decide whether to amplify or revert the active probe."""
        if not self._active_probe:
            return

        measurements = self._active_probe.measurements
        avg_gap_delta = sum(m["gap_delta"] for m in measurements) / len(measurements)
        avg_orbit_delta = sum(m["orbit_delta"] for m in measurements) / len(measurements)

        if avg_gap_delta < -0.01 and avg_orbit_delta > 0:
            # Gap decreasing AND orbit improving → AMPLIFY
            self._active_probe.status = ProbeStatus.AMPLIFIED
            self._active_probe.decision = "amplify"
            logger.info("Probe %s AMPLIFIED: gap_delta=%.3f orbit_delta=%.3f",
                        self._active_probe.probe_id, avg_gap_delta, avg_orbit_delta)
        elif avg_gap_delta > 0.01:
            # Gap increasing → REVERT
            self._active_probe.status = ProbeStatus.REVERTED
            self._active_probe.decision = "revert"
            logger.info("Probe %s REVERTED: gap_delta=%.3f",
                        self._active_probe.probe_id, avg_gap_delta)
        else:
            # Ambiguous → REVERT (conservative)
            self._active_probe.status = ProbeStatus.REVERTED
            self._active_probe.decision = "revert"
            logger.info("Probe %s REVERTED (ambiguous): gap_delta=%.3f",
                        self._active_probe.probe_id, avg_gap_delta)

        self._log_probe(self._active_probe)
        self._active_probe = None

    def get_active_probe(self) -> Optional[Probe]:
        return self._active_probe

    def get_history(self, n: int = 20) -> list[dict]:
        if not self._history_path.exists():
            return []
        lines = self._history_path.read_text().strip().split("\n")
        results = []
        for line in reversed(lines):
            if line.strip():
                try:
                    results.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            if len(results) >= n:
                break
        return list(reversed(results))

    def stats(self) -> dict:
        history = self.get_history(100)
        amplified = sum(1 for h in history if h.get("decision") == "amplify")
        reverted = sum(1 for h in history if h.get("decision") == "revert")
        return {
            "probes_applied": self._probes_applied,
            "amplified": amplified,
            "reverted": reverted,
            "active_probe": self._active_probe.probe_id if self._active_probe else None,
            "current_condition": self.detect_condition().value,
        }

    def _log_probe(self, probe: Probe) -> None:
        self._history_path.parent.mkdir(parents=True, exist_ok=True)
        with self._history_path.open("a") as f:
            f.write(probe.model_dump_json() + "\n")
