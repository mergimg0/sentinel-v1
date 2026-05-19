"""Meta-AutoResearch — monitors AutoResearch hypothesis quality.

Evaluates which hypotheses from AutoResearch patterns (1-4) are confirmed
vs false positives, and adjusts pattern confidence multipliers. Runs on
2x the AutoResearch interval.

The meta-loop: evaluate → adjust → report
  - Confirmed: hypothesis predicted change AND change happened
  - False positive: hypothesis predicted issue AND no change after 10 iterations
  - Adjustment: patterns with low confirmation rates get reduced confidence
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import config
from models import ContextEntry
from state import StateManager

logger = logging.getLogger("sentinel")

# AutoResearch pattern names (from autoresearch.py _hypothesize)
PATTERN_NAMES = [
    "recurring_problem",
    "convergence_stall",
    "knowledge_gap",
    "weight_collapse",
]

# Default multipliers (1.0 = no change)
DEFAULT_MULTIPLIERS = {p: 1.0 for p in PATTERN_NAMES}


class MetaAutoResearch:
    """Higher-order optimizer for AutoResearch hypothesis quality."""

    def __init__(self, state_manager: StateManager):
        self.state = state_manager
        self.log_path = state_manager.state_dir / "meta_autoresearch_log.jsonl"
        self.state_path = state_manager.state_dir / "meta_autoresearch_state.json"

    def load_multipliers(self) -> dict[str, float]:
        """Load per-pattern confidence multipliers."""
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text())
            except (json.JSONDecodeError, KeyError):
                pass
        return dict(DEFAULT_MULTIPLIERS)

    def save_multipliers(self, multipliers: dict[str, float]) -> None:
        """Save per-pattern confidence multipliers."""
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(multipliers, indent=2))
        tmp.rename(self.state_path)

    def evaluate_hypotheses(self) -> list[dict]:
        """Evaluate recent AutoResearch hypotheses against GRPO trajectory.

        Returns list of evaluation results.
        """
        # Read research_finding entries from insight_miner context library
        entries = self.state.read_context_library("insight_miner")
        findings = [e for e in entries if e.entry_type == "research_finding"]

        if not findings:
            return []

        evaluations = []

        for finding in findings[-20:]:  # evaluate last 20
            hyp_type = self._classify_hypothesis(finding)
            if not hyp_type:
                continue

            confirmed = self._check_confirmation(finding, hyp_type)
            evaluations.append({
                "entry_id": finding.entry_id,
                "type": hyp_type,
                "content": finding.content[:200],
                "confirmed": confirmed,
                "ts": datetime.now(timezone.utc).isoformat(),
            })

        # Log evaluations
        if evaluations:
            with self.log_path.open("a") as f:
                for ev in evaluations:
                    f.write(json.dumps(ev) + "\n")

        return evaluations

    def _classify_hypothesis(self, entry: ContextEntry) -> str | None:
        """Classify a research finding into one of the 4 pattern types."""
        content_lower = entry.content.lower()
        tags = [t.lower() for t in entry.tags]

        if "corrections" in tags or "recurring" in content_lower:
            return "recurring_problem"
        if "convergence" in tags or "stall" in content_lower:
            return "convergence_stall"
        if "gap" in tags or "zero context" in content_lower:
            return "knowledge_gap"
        if "weights" in tags or "near the floor" in content_lower:
            return "weight_collapse"
        return None

    def _check_confirmation(self, finding: ContextEntry, hyp_type: str) -> bool | None:
        """Check if a hypothesis was confirmed by subsequent GRPO changes.

        Returns True (confirmed), False (false positive), or None (too early).
        """
        # Get the mode mentioned in the finding
        mode = None
        for tag in finding.tags:
            if tag in config.MODES:
                mode = tag
                break

        if not mode:
            return None  # can't verify without a mode

        sos = self.state.load_sos(mode)

        if hyp_type == "convergence_stall":
            # Confirmed if gap decreased since finding was created
            if sos.convergence_gap < 0.4:
                return True  # stall resolved
            if sos.iteration > 10:
                return False  # stall persists but more data needed
            return None

        if hyp_type == "weight_collapse":
            # Check if the collapsed weight recovered
            for tag in finding.tags:
                if tag in sos.weights:
                    if sos.weights[tag] > config.GRPO_WEIGHT_FLOOR * 2:
                        return True  # weight recovered
                    return False  # still near floor
            return None

        if hyp_type == "knowledge_gap":
            # Check if context library now has entries
            entries = self.state.read_context_library(mode)
            if len(entries) > 0:
                return True  # gap filled
            return False

        if hyp_type == "recurring_problem":
            # Check if corrections decreased
            events = self.state.read_recent_events(n=20, event_types=["scoring"])
            corrections = sum(1 for e in events if e.get("user_correction"))
            if corrections < 2:
                return True  # corrections resolved
            return False

        return None

    def adjust_pattern_confidence(self, evaluations: list[dict]) -> dict[str, float]:
        """Adjust per-pattern confidence multipliers based on evaluation results.

        confirmation_rate < 0.2 → multiply by 0.5 (reduce noise)
        confirmation_rate > 0.8 → multiply by 1.2 (amplify signal)
        """
        multipliers = self.load_multipliers()

        # Count confirmations per pattern
        counts: dict[str, dict[str, int]] = {p: {"confirmed": 0, "total": 0} for p in PATTERN_NAMES}

        # Include historical evaluations
        if self.log_path.exists():
            for line in self.log_path.read_text().strip().split("\n"):
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                    ptype = ev.get("type", "")
                    if ptype in counts and ev.get("confirmed") is not None:
                        counts[ptype]["total"] += 1
                        if ev["confirmed"]:
                            counts[ptype]["confirmed"] += 1
                except json.JSONDecodeError:
                    continue

        # Adjust multipliers
        for pattern, stats in counts.items():
            if stats["total"] < 3:
                continue  # not enough data
            rate = stats["confirmed"] / stats["total"]
            if rate < 0.2:
                multipliers[pattern] = max(0.1, multipliers.get(pattern, 1.0) * 0.5)
                logger.info(f"MetaAR: {pattern} confirmation rate {rate:.2f} → multiplier reduced to {multipliers[pattern]:.2f}")
            elif rate > 0.8:
                multipliers[pattern] = min(2.0, multipliers.get(pattern, 1.0) * 1.2)
                logger.info(f"MetaAR: {pattern} confirmation rate {rate:.2f} → multiplier increased to {multipliers[pattern]:.2f}")

        self.save_multipliers(multipliers)
        return multipliers

    def run_cycle(self) -> dict:
        """Run one meta-autoresearch cycle.

        Returns summary of evaluations and adjustments.
        """
        evaluations = self.evaluate_hypotheses()
        multipliers = self.adjust_pattern_confidence(evaluations)

        # Store meta-finding in context library
        if evaluations:
            confirmed_count = sum(1 for e in evaluations if e.get("confirmed") is True)
            false_count = sum(1 for e in evaluations if e.get("confirmed") is False)
            entry = ContextEntry(
                entry_type="meta_research_finding",
                mode="insight_miner",
                content=(
                    f"Meta-AR cycle: {len(evaluations)} hypotheses evaluated, "
                    f"{confirmed_count} confirmed, {false_count} false positives. "
                    f"Multipliers: {json.dumps({k: round(v, 2) for k, v in multipliers.items()})}"
                ),
                confidence=0.8,
                tags=["meta_autoresearch", "evaluation"],
                source_session="meta-autoresearch",
            )
            self.state.append_context_library("insight_miner", entry)

        return {
            "evaluations": len(evaluations),
            "confirmed": sum(1 for e in evaluations if e.get("confirmed") is True),
            "false_positives": sum(1 for e in evaluations if e.get("confirmed") is False),
            "multipliers": multipliers,
        }
