"""Novelty Engine — creative meta-mode for system self-improvement.

SOS framing: The novelty engine is a basin exploration mechanism
(Def 2.15, Theorem 2.19). When a mode's orbit converges to a low-ceiling
basin B with local bound M_B, novelties propose modifications to the
evaluator E or constraint set C that effectively raise M_B or kick the
orbit into a higher-ceiling basin B'. Validation checks whether the
novelty actually increased M_B (improvement_pct > 0). Failed novelties
are retired — they found no better basin.

Scans system telemetry for improvement opportunities, tracks the
lifecycle of implemented novelties, and validates whether they actually
improved their target metrics.

Novelty lifecycle: proposed → approved → implemented → validated → retired
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import config
from state import StateManager

logger = logging.getLogger("sentinel")


class NoveltyEngine:
    """Systematic creative improvement engine for Sentinel."""

    def __init__(self, state_manager: StateManager):
        self.state = state_manager
        self.novelty_log = state_manager.state_dir / "novelty_log.jsonl"
        self.implemented_log = state_manager.state_dir / "novelty_implemented.jsonl"

    def scan_for_opportunities(
        self,
        events: list[dict],
        grpo_state: dict,
        dag_history: list[dict],
    ) -> list[dict]:
        """Detect improvement opportunities from system telemetry.

        Returns list of opportunities with expected impact and complexity.
        """
        opportunities = []

        # Pattern 1: GRPO weight oscillation without convergence
        for mode, sos_data in grpo_state.items():
            orbit = sos_data.get("orbit", [])
            if len(orbit) >= 6:
                recent = orbit[-6:]
                deltas = [abs(recent[i] - recent[i - 1]) for i in range(1, len(recent))]
                mean_delta = sum(deltas) / len(deltas)
                if mean_delta > 0.02 and sos_data.get("convergence_gap", 1.0) > 0.4:
                    opportunities.append({
                        "type": "oscillation",
                        "description": f"Mode {mode} oscillating (mean Δ={mean_delta:.4f}) without converging",
                        "expected_impact": "medium",
                        "implementation_complexity": "medium",
                        "suggested_route": "LIGHTWEIGHT",
                        "target_metric": f"{mode}.convergence_gap",
                    })

        # Pattern 2: DAG routing mismatch
        if dag_history:
            full_dag_count = sum(1 for d in dag_history if d.get("type") == "dag_route" and d.get("route") == "FULL_DAG")
            total_routes = sum(1 for d in dag_history if d.get("type") == "dag_route")
            if total_routes > 5 and full_dag_count / total_routes > 0.6:
                opportunities.append({
                    "type": "routing_overuse",
                    "description": f"FULL_DAG used {full_dag_count}/{total_routes} times — threshold may be too sensitive",
                    "expected_impact": "low",
                    "implementation_complexity": "low",
                    "suggested_route": "DIRECT",
                    "target_metric": "dag.efficiency",
                })

        # Pattern 3: Repeated injection dedup
        injection_texts: dict[str, int] = {}
        for e in events:
            if e.get("type") == "injection_delivered":
                for sel in e.get("selected", []):
                    text = sel.get("text", "")[:100]
                    injection_texts[text] = injection_texts.get(text, 0) + 1
        repeated = {t: c for t, c in injection_texts.items() if c >= 3}
        if repeated:
            top = max(repeated, key=lambda k: repeated[k])
            opportunities.append({
                "type": "injection_dedup",
                "description": f"Injection repeated {repeated[top]}x: '{top[:60]}...'",
                "expected_impact": "low",
                "implementation_complexity": "low",
                "suggested_route": "DIRECT",
                "target_metric": "injection.uniqueness",
            })

        # Pattern 4: Mode with very high adoption (curriculum expansion)
        for mode, sos_data in grpo_state.items():
            accept_rate = sos_data.get("extraction_accept_rate", 0.5)
            if accept_rate > 0.9 and sos_data.get("iteration", 0) > 10:
                opportunities.append({
                    "type": "curriculum_expansion",
                    "description": f"Mode {mode} has {accept_rate:.0%} adoption — suggest harder injection categories",
                    "expected_impact": "high",
                    "implementation_complexity": "medium",
                    "suggested_route": "LIGHTWEIGHT",
                    "target_metric": f"{mode}.adoption_breadth",
                })

        # Pattern 5: Cross-mode duplicate findings
        mode_findings: dict[str, list[str]] = {}
        for e in events:
            if e.get("type") == "auto_injection_queued":
                mode = e.get("rule", "")
                text = e.get("file", "")
                if mode not in mode_findings:
                    mode_findings[mode] = []
                mode_findings[mode].append(text)
        # Check overlap between modes
        modes_list = list(mode_findings.keys())
        for i, m1 in enumerate(modes_list):
            for m2 in modes_list[i + 1:]:
                overlap = set(mode_findings[m1]) & set(mode_findings[m2])
                if len(overlap) > 2:
                    opportunities.append({
                        "type": "mode_overlap",
                        "description": f"Modes {m1} and {m2} both flagged {len(overlap)} identical files",
                        "expected_impact": "medium",
                        "implementation_complexity": "high",
                        "suggested_route": "FULL_DAG",
                        "target_metric": "mode.specialization",
                    })

        return opportunities

    def track_novelty(
        self, novelty_id: str, description: str, status: str = "proposed",
        target_metric: str = "", baseline_value: float = 0.0,
    ) -> None:
        """Log a novelty to novelty_log.jsonl."""
        entry = {
            "novelty_id": novelty_id,
            "description": description,
            "status": status,
            "target_metric": target_metric,
            "baseline_value": baseline_value,
            "ts": datetime.now(timezone.utc).isoformat(),
        }
        with self.novelty_log.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    def read_novelties(self, status: str | None = None) -> list[dict]:
        """Read novelties, optionally filtered by status."""
        if not self.novelty_log.exists():
            return []
        entries = []
        for line in self.novelty_log.read_text().strip().split("\n"):
            if line.strip():
                try:
                    entry = json.loads(line)
                    if status is None or entry.get("status") == status:
                        entries.append(entry)
                except json.JSONDecodeError:
                    continue
        return entries

    def validate_implemented(self) -> list[dict]:
        """For each implemented novelty, check if it improved the target metric."""
        implemented = self.read_novelties(status="implemented")
        validations = []

        for novelty in implemented:
            metric = novelty.get("target_metric", "")
            baseline = novelty.get("baseline_value", 0.0)
            current = self._read_metric(metric)

            if current is not None:
                improvement = current - baseline
                improvement_pct = (improvement / baseline * 100) if baseline != 0 else 0.0
                validations.append({
                    "novelty_id": novelty["novelty_id"],
                    "target_metric": metric,
                    "baseline": baseline,
                    "current": current,
                    "improvement_pct": round(improvement_pct, 2),
                    "validated": improvement > 0,
                })

        return validations

    def _read_metric(self, metric: str) -> float | None:
        """Read a metric value from system state."""
        if not metric:
            return None

        parts = metric.split(".")
        if len(parts) == 2:
            mode, key = parts
            if mode in config.MODES:
                sos = self.state.load_sos(mode)
                if key == "convergence_gap":
                    return sos.convergence_gap
                if key == "adoption_breadth":
                    breadth = sos.category_breadth
                    return sum(breadth.values()) / len(breadth) if breadth else 0.0
                if key in sos.weights:
                    return sos.weights[key]

        return None

    def run_cycle(self) -> dict:
        """Run one novelty scan cycle. Returns summary."""
        events = self.state.read_recent_events(n=100)
        grpo_state = {}
        for mode in config.MODES:
            sos = self.state.load_sos(mode)
            grpo_state[mode] = {
                "orbit": sos.orbit,
                "convergence_gap": sos.convergence_gap,
                "iteration": sos.iteration,
                "extraction_accept_rate": sos.extraction_accept_rate,
            }

        # Try to read DAG history
        dag_history = []
        dag_log = self.state.state_dir / "dag_executions.jsonl"
        if dag_log.exists():
            for line in dag_log.read_text().strip().split("\n"):
                if line.strip():
                    try:
                        dag_history.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue

        opportunities = self.scan_for_opportunities(events, grpo_state, dag_history)
        validations = self.validate_implemented()

        # Track new opportunities
        for opp in opportunities:
            self.track_novelty(
                novelty_id=f"novelty-{opp['type']}-{len(self.read_novelties())}",
                description=opp["description"],
                target_metric=opp.get("target_metric", ""),
            )

        return {
            "opportunities": len(opportunities),
            "opportunity_types": [o["type"] for o in opportunities],
            "validations": len(validations),
            "validated_positive": sum(1 for v in validations if v["validated"]),
        }
