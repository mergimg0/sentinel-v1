"""Coordination DAG v3 — GRPO-aware routing and execution.

Routes findings through the optimal mode pipeline based on complexity.
Mandatory IM synthesis step for FULL_DAG executions.
Conflict resolution via meta-GRPO weights.
All executions are GRPO-observable via structured dag_event logging.

DAG levels:
  DIRECT — single-mode fix, no pipeline (security hotfixes, <100 lines)
  LIGHTWEIGHT — spec-only pipeline (PF writes spec, skip synthesis)
  FULL_DAG — full pipeline (PF+AS → IM synthesis → OT verification → deliver)
"""

from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timezone

import config
from meta_grpo import MetaGRPO
from models import Insight
from state import StateManager

logger = logging.getLogger("sentinel")

# Routing thresholds
DIRECT_LINE_THRESHOLD = 100
FULL_DAG_FILE_THRESHOLD = 3


class CoordinationDAG:
    """Routes findings through optimal mode pipeline. GRPO-observable."""

    def __init__(self, state_manager: StateManager):
        self.state = state_manager
        self.dag_log_path = state_manager.state_dir / "dag_executions.jsonl"

    def route(self, finding: dict) -> str:
        """Complexity router. Returns DIRECT, LIGHTWEIGHT, or FULL_DAG.

        Logs routing decision for GRPO observability (AutoResearch Pattern 6).
        """
        severity = finding.get("severity", "info")
        lines_estimate = finding.get("lines_estimate", 50)
        files_estimate = finding.get("files_estimate", 1)
        is_security = severity in ("critical", "high") or finding.get("category") == "security"
        is_structural = finding.get("category") in ("architecture", "structural", "refactor")
        new_files = finding.get("new_file_count", 0)

        if is_security and lines_estimate < DIRECT_LINE_THRESHOLD:
            route = "DIRECT"
        elif is_structural or files_estimate > FULL_DAG_FILE_THRESHOLD:
            route = "FULL_DAG"
        elif new_files == 1:
            route = "LIGHTWEIGHT"
        else:
            route = "LIGHTWEIGHT"

        # Gap 6: Convergence-aware routing upgrade
        if route == "LIGHTWEIGHT" and finding.get("project"):
            try:
                from convergence_predictor import predict_convergence
                prediction = predict_convergence(
                    finding["project"],
                    finding.get("target_mode", "arch_sentinel"),
                    n_ahead=5,
                )
                if prediction.stall_detected or prediction.convergence_velocity < -0.01:
                    route = "FULL_DAG"
                    logger.info("DAG router: LIGHTWEIGHT→FULL_DAG (stall predicted, velocity=%.4f)",
                                prediction.convergence_velocity)
            except Exception:
                pass

        # Log routing decision for GRPO observability
        self._log_dag_event("dag_route", {
            "finding_id": finding.get("id", "unknown"),
            "route": route,
            "severity": severity,
            "lines_estimate": lines_estimate,
            "files_estimate": files_estimate,
            "is_security": is_security,
            "is_structural": is_structural,
        })

        return route

    def plan_full_dag(self, finding: dict) -> list[dict]:
        """Plan a FULL_DAG execution. Returns ordered phase list.

        Phase 1:   Fan-out to PF + AS (parallel)
        Phase 2:   MANDATORY IM synthesis (merges PF+AS, resolves conflicts)
        Phase 2.5: Sandbox pre-simulation (abort if predicted regression)
        Phase 3:   OT verification (adversarial review)
        Phase 4:   Deliver to working terminal
        Phase 5:   Post-impl validation (TE + Coach)
        """
        finding_id = finding.get("id", "unknown")
        project = finding.get("project", "")
        phases = [
            {
                "phase": 1,
                "name": "fan_out_spec",
                "targets": ["prompt_forge", "arch_sentinel"],
                "parallel": True,
                "description": "PF writes spec, AS writes integration map",
                "inject_template": (
                    f"SPEC REQUEST: {finding.get('content', '')[:500]}. "
                    f"Write a spec with exact file:line targets."
                ),
            },
            {
                "phase": 2,
                "name": "im_synthesis",
                "targets": ["insight_miner"],
                "parallel": False,
                "description": "MANDATORY: IM merges PF+AS outputs, resolves conflicts",
                "inject_template": (
                    f"SYNTHESIS REQUEST for {finding_id}: "
                    "Merge the PF spec and AS integration map. "
                    "Resolve conflicts using meta-GRPO weight priority. "
                    "Output a single unified plan."
                ),
            },
            {
                "phase": 2.5,
                "name": "sandbox_presimulation",
                "targets": [],
                "parallel": False,
                "description": "Sandbox pre-simulation: predict quality impact before OT verification",
                "sandbox": True,
                "project": project,
            },
            {
                "phase": 3,
                "name": "ot_verification",
                "targets": ["orange_team"],
                "parallel": False,
                "description": "OT adversarial review of synthesized plan",
                "inject_template": (
                    f"ADVERSARIAL REVIEW for {finding_id}: "
                    "Review the synthesized plan for security issues, "
                    "edge cases, and implementation risks."
                ),
            },
            {
                "phase": 4,
                "name": "deliver",
                "targets": ["working_terminal"],
                "parallel": False,
                "description": "Deliver final plan (synthesis + OT constraints)",
            },
            {
                "phase": 5,
                "name": "post_validation",
                "targets": ["token_economist", "coach"],
                "parallel": True,
                "description": "TE validates token efficiency, Coach scores coordination",
            },
        ]

        self._log_dag_event("dag_planned", {
            "finding_id": finding_id,
            "phases": len(phases),
            "targets": [t for p in phases for t in p["targets"]],
        })

        return phases

    def execute_phase(self, phase: dict, finding_id: str) -> dict:
        """Execute a single DAG phase by queuing injections to target modes.

        Phase 2.5 (sandbox) runs a sandbox simulation instead of injecting.
        Returns execution result for logging.
        """
        # Phase 2.5: Sandbox pre-simulation
        if phase.get("sandbox"):
            try:
                from sandbox import SandboxManager, simulate_grpo
                manager = SandboxManager()
                project = phase.get("project", "")
                sb = manager.create(f"dag-presim-{finding_id}", source_project=project, ttl_seconds=300)
                trajectory = simulate_grpo(sb, "arch_sentinel", 10)
                manager.destroy(sb.name)

                predicted_regression = trajectory.final_score < 0.4
                self._log_dag_event("dag_sandbox_presim", {
                    "finding_id": finding_id,
                    "final_score": trajectory.final_score,
                    "convergence_gap": trajectory.convergence_gap,
                    "predicted_regression": predicted_regression,
                })
                return {
                    "phase": phase["phase"],
                    "name": phase["name"],
                    "sandbox_result": {
                        "final_score": trajectory.final_score,
                        "predicted_regression": predicted_regression,
                    },
                    "abort": predicted_regression,
                }
            except Exception as e:
                return {"phase": phase["phase"], "name": phase["name"], "sandbox_error": str(e)}

        results = []
        template = phase.get("inject_template", "")

        for target in phase["targets"]:
            if target == "working_terminal":
                continue  # delivery is handled by the injection queue

            if template:
                insight = Insight(
                    insight_id=f"dag-{finding_id}-phase{phase['phase']}-{target}",
                    mode=target,
                    injectable_text=f"[SENTINEL:DAG] {template}",
                    confidence=0.9,
                    status="approved",
                )
                self.state.queue_injection(insight)
                results.append({"target": target, "injected": True})

        self._log_dag_event("dag_phase_executed", {
            "finding_id": finding_id,
            "phase": phase["phase"],
            "name": phase["name"],
            "targets": phase["targets"],
            "results": results,
        })

        return {
            "phase": phase["phase"],
            "name": phase["name"],
            "results": results,
        }

    def resolve_conflict(
        self,
        pf_output: dict,
        im_synthesis: dict,
        meta_weights: dict[str, float],
    ) -> dict:
        """Resolve conflicts between PF spec and IM synthesis.

        (a) Compare meta-GRPO weights: higher-weighted mode wins
        (b) If weights within 0.05: flag for Coach tiebreak
        (c) Log conflict + resolution
        """
        pf_weight = meta_weights.get("prompt_forge", 0.0)
        im_weight = meta_weights.get("insight_miner", 0.0)

        if abs(pf_weight - im_weight) < 0.05:
            resolution = "coach_tiebreak"
            winner = "coach"
        elif pf_weight > im_weight:
            resolution = "meta_grpo_weight"
            winner = "prompt_forge"
        else:
            resolution = "meta_grpo_weight"
            winner = "insight_miner"

        result = {
            "resolution_method": resolution,
            "winner": winner,
            "pf_weight": round(pf_weight, 4),
            "im_weight": round(im_weight, 4),
            "pf_output_preview": str(pf_output.get("content", ""))[:200],
            "im_synthesis_preview": str(im_synthesis.get("content", ""))[:200],
        }

        self._log_dag_event("dag_conflict_resolved", result)
        return result

    def compute_dag_reward(self, execution: dict) -> dict:
        """Compute GRPO reward for the DAG execution itself.

        Metrics:
        - phases_completed: fraction of planned phases that executed
        - conflict_count: number of conflicts (fewer = better)
        - routing_accuracy: was the route appropriate for the outcome?
        """
        planned = execution.get("planned_phases", 1)
        completed = execution.get("completed_phases", 0)
        conflicts = execution.get("conflict_count", 0)
        route = execution.get("route", "LIGHTWEIGHT")

        completion_rate = completed / max(planned, 1)
        conflict_penalty = min(0.3, 0.1 * conflicts)

        # Route efficiency: DIRECT should be fast, FULL_DAG slower but thorough
        route_bonus = {
            "DIRECT": 0.1 if completion_rate == 1.0 else 0.0,
            "LIGHTWEIGHT": 0.05 if completion_rate >= 0.8 else 0.0,
            "FULL_DAG": 0.1 if completion_rate >= 0.6 else -0.1,
        }.get(route, 0.0)

        reward = max(0.0, min(1.0, completion_rate - conflict_penalty + route_bonus))

        result = {
            "reward": round(reward, 4),
            "completion_rate": round(completion_rate, 4),
            "conflict_penalty": round(conflict_penalty, 4),
            "route_bonus": round(route_bonus, 4),
        }

        self._log_dag_event("dag_reward", {**result, "route": route})
        return result

    def _log_dag_event(self, event_type: str, data: dict) -> None:
        """Structured DAG event logging for observability."""
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "type": event_type,
            **data,
        }
        try:
            with self.dag_log_path.open("a") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception:
            pass

    def read_dag_log(self, n: int = 50) -> list[dict]:
        """Read recent DAG execution events."""
        if not self.dag_log_path.exists():
            return []
        lines = self.dag_log_path.read_text().strip().split("\n")
        entries = []
        for line in reversed(lines):
            if line.strip():
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            if len(entries) >= n:
                break
        return list(reversed(entries))
