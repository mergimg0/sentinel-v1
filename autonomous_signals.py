"""Autonomous GRPO Signal Bridge — converts worker outcomes into GRPO-compatible signals.

Gaps addressed:
  G9:  Synthetic Interaction objects from worker outcomes
  G11: Failure analysis -> auto-fix spec generation
  G12: Meta-GRPO awareness of autonomous outcomes

The bridge is the critical missing link between the Hive (execution) and
GRPO (learning). Without it, autonomous mode has zero learning signal.

Signal flow:
  Worker outcome (graduated/failed/timeout)
    -> SyntheticSignalGenerator.from_worker_result()
        -> Interaction object (source_system="autonomous")
            -> injected into project interactions dict
                -> GRPO evaluator scores it
                    -> weights shift
                        -> next cycle generates better specs
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

import config
from models import Interaction

logger = logging.getLogger("sentinel")


# --- G9: Synthetic Signal Generation ---


class SyntheticSignalGenerator:
    """Convert Hive worker outcomes into GRPO-compatible Interaction objects."""

    # Quality scores calibrated against grpo.py:297 _heuristic_score()
    # See spec section 2 "Signal Quality Calibration" for derivation.
    QUALITY_MAP = {
        "graduated":           0.90,
        "pending_approval":    0.70,
        "verification_failed": 0.20,
        "timeout":             0.15,
        "merge_failed":        0.25,
        "conflict_hold":       0.40,
        "sandbox_regression":  0.10,
        "error":               0.10,
        "cli_failed":          0.10,
        "worktree_failed":     0.10,
        "disk_low":            0.50,  # neutral — not a spec quality signal
        "preflight_failed":    0.50,  # neutral — infrastructure issue
    }

    POSITIVE_STATUSES = {"graduated", "pending_approval"}
    NEGATIVE_STATUSES = {
        "verification_failed", "timeout", "merge_failed",
        "sandbox_regression", "error", "cli_failed",
    }
    NEUTRAL_STATUSES = {"conflict_hold", "disk_low", "preflight_failed", "worktree_failed"}

    @classmethod
    def from_worker_result(
        cls,
        result: dict,
        cycle: int,
        index: int = 0,
    ) -> Interaction:
        """Create a synthetic Interaction from a Hive worker result.

        Args:
            result: Return dict from HiveOrchestrator.act()
                    Keys: status, worker_id, spec_id, spec_mode, verification, exit_code
            cycle: Autonomous loop cycle number
            index: Index within the cycle (for unique turn numbers)

        Returns:
            Interaction with source_system="autonomous" and pre-scored fields.
        """
        status = result.get("status", "error")
        spec_id = result.get("spec_id", "unknown")
        spec_mode = result.get("spec_mode", "arch_sentinel")
        worker_id = result.get("worker_id", "unknown")

        quality = cls.QUALITY_MAP.get(status, 0.5)
        is_positive = status in cls.POSITIVE_STATUSES
        is_negative = status in cls.NEGATIVE_STATUSES

        interaction = Interaction(
            turn=cycle * 1000 + index,
            user_prompt=f"[AUTONOMOUS] spec={spec_id} worker={worker_id} status={status}",
            turn_ts=datetime.now(timezone.utc).isoformat(),
            source_system="autonomous",
            response_quality=quality,
            user_correction=is_negative,
            task_completed=is_positive and status == "graduated",
        )

        if is_positive:
            interaction.insights_adopted = [{
                "mode": spec_mode,
                "text": f"autonomous:{status}:{spec_id}",
                "explicit": True,
                "source": "autonomous_bridge",
            }]
        elif is_negative:
            failure_reason = cls._extract_failure_reason(result)
            interaction.insights_dismissed = [{
                "mode": spec_mode,
                "text": f"autonomous:{status}:{spec_id}",
                "explicit": True,
                "reason": failure_reason or status,
                "source": "autonomous_bridge",
            }]

        return interaction

    @classmethod
    def from_dead_letter(
        cls,
        spec: dict,
        reason: str,
        cycle: int,
        index: int = 0,
    ) -> Interaction:
        """Create a synthetic Interaction from a dead letter entry.

        Dead letter = spec that failed sandbox simulation or was rejected
        before reaching a worker. Strong negative signal.
        """
        spec_mode = spec.get("mode", spec.get("source_mode", "arch_sentinel"))
        spec_id = spec.get("insight_id", "unknown")
        quality = cls.QUALITY_MAP.get(reason, 0.10)

        interaction = Interaction(
            turn=cycle * 1000 + 900 + index,  # 900-offset for dead letters
            user_prompt=f"[AUTONOMOUS:DEAD_LETTER] spec={spec_id} reason={reason}",
            turn_ts=datetime.now(timezone.utc).isoformat(),
            source_system="autonomous",
            response_quality=quality,
            user_correction=True,
            task_completed=False,
            insights_dismissed=[{
                "mode": spec_mode,
                "text": f"dead_letter:{reason}:{spec_id}",
                "explicit": True,
                "reason": reason,
                "source": "autonomous_bridge",
            }],
        )
        return interaction

    @staticmethod
    def _extract_failure_reason(result: dict) -> str:
        """Extract the specific failure reason from verification checks."""
        verification = result.get("verification", {})
        checks = verification.get("checks", [])
        failed_checks = [c for c in checks if not c.get("passed")]
        if failed_checks:
            return "; ".join(
                f"{c.get('check', '?')}: {c.get('error', c.get('output', '?'))[:80]}"
                for c in failed_checks
            )
        return result.get("status", "unknown")


# --- G11: Failure Analysis ---


class FailureAnalyzer:
    """Analyze worker failures and generate fix specs.

    Reads the graduation verification result, categorizes the failure,
    and produces a fix spec for fixable failures.

    Non-fixable failures (critical path, lean4) go to dead letter.
    Fixable failures (syntax errors, test failures) produce a new spec
    that targets the specific failure.

    Retry tracking: each fix spec carries parent_id pointing to the
    original spec. If the parent chain length >= MAX_FIX_RETRIES_PER_SPEC,
    the spec goes to dead letter permanently.
    """

    MAX_FIX_RETRIES = config.MAX_FIX_RETRIES_PER_SPEC

    FIXABLE_CHECKS = {"syntax", "test_suite"}
    UNFIXABLE_CHECKS = {"critical_path", "complexity_gate", "lean4_verification"}
    # Simulation checks: informational, do not block fix spec generation
    IGNORABLE_CHECKS = {"grpo_sim", "delivery_sim"}

    def __init__(self, project_path: str):
        self.project_path = project_path

    def analyze(self, result: dict) -> dict:
        """Analyze a worker failure and return action.

        Returns:
            {
                "action": "fix_spec" | "dead_letter" | "skip",
                "fix_spec": dict | None,
                "reason": str,
                "failed_checks": list,
            }
        """
        verification = result.get("verification", {})
        checks = verification.get("checks", [])
        failed_checks = [c for c in checks if not c.get("passed")]

        if not failed_checks:
            return {"action": "skip", "reason": "no failed checks", "failed_checks": []}

        # Check retry count (prevent infinite fix loops)
        spec_id = result.get("spec_id", "")
        parent_chain_length = self._count_parent_chain(spec_id)
        if parent_chain_length >= self.MAX_FIX_RETRIES:
            return {
                "action": "dead_letter",
                "reason": f"max retries ({self.MAX_FIX_RETRIES}) exceeded for chain starting at {spec_id}",
                "failed_checks": failed_checks,
            }

        # Categorize failures
        fixable = []
        unfixable = []
        for check in failed_checks:
            check_name = check.get("check", "")
            check_base = check_name.split(":")[0] if ":" in check_name else check_name
            if check_base in self.FIXABLE_CHECKS:
                fixable.append(check)
            elif check_base in self.IGNORABLE_CHECKS:
                pass  # Simulation checks don't block fix spec generation
            else:
                unfixable.append(check)

        # If ANY unfixable check failed, dead letter the whole thing
        if unfixable:
            return {
                "action": "dead_letter",
                "reason": f"unfixable checks failed: {[c.get('check') for c in unfixable]}",
                "failed_checks": failed_checks,
            }

        # All failures are fixable — generate fix spec
        fix_spec = self._generate_fix_spec(result, fixable)
        if fix_spec:
            return {
                "action": "fix_spec",
                "fix_spec": fix_spec,
                "reason": f"fixable: {[c.get('check') for c in fixable]}",
                "failed_checks": failed_checks,
            }

        return {"action": "dead_letter", "reason": "could not generate fix spec", "failed_checks": failed_checks}

    def _generate_fix_spec(self, result: dict, failed_checks: list) -> dict | None:
        """Generate a fix spec from failed checks."""
        spec_id = result.get("spec_id", "unknown")
        worker_id = result.get("worker_id", "unknown")
        modified_files = result.get("verification", {}).get("modified_files", [])

        fix_parts = []
        for check in failed_checks:
            check_name = check.get("check", "")
            check_base = check_name.split(":")[0]

            if check_base == "syntax":
                fix_parts.append(self._fix_from_syntax_error(check))
            elif check_base == "test_suite":
                fix_parts.append(self._fix_from_test_failure(check))

        fix_parts = [p for p in fix_parts if p]
        if not fix_parts:
            return None

        fix_text = f"""# FIX SPEC: Repair failures from {spec_id}

**Parent spec:** {spec_id}
**Worker:** {worker_id}
**Files previously modified:** {', '.join(modified_files)}

## Failures to Fix

{chr(10).join(fix_parts)}

## Scope Lock

Only modify files listed above. Do not expand scope.

## Anti-Drift Rules

- Fix ONLY the failures described above
- Do NOT add features, refactor, or "improve" surrounding code
- Do NOT modify files that were not modified by the parent spec
- Run tests after fixing to verify the fix works
"""

        return {
            "insight_id": f"fix-{spec_id[:30]}-{int(datetime.now(timezone.utc).timestamp())}",
            "mode": result.get("spec_mode", "arch_sentinel"),
            "injectable_text": fix_text,
            "confidence": 0.85,
            "project": config.project_id(self.project_path),
            "parent_id": spec_id,
        }

    def _fix_from_syntax_error(self, check: dict) -> str:
        """Generate fix instructions from a syntax error check."""
        error = check.get("error", "")
        check_name = check.get("check", "")
        file_path = check_name.split(":", 1)[1] if ":" in check_name else ""

        lines = [f"### Syntax Error in `{file_path}`", "", f"**Error:** `{error}`", ""]

        line_match = re.search(r'line (\d+)', error)
        if line_match and file_path:
            line_num = int(line_match.group(1))
            lines.append(f"1. Read `{file_path}` around line {line_num} (+/- 10 lines)")
            lines.append(f"2. Fix the syntax error at line {line_num}")
            lines.append(f"3. Verify the file parses: `python3 -c \"import ast; ast.parse(open('{file_path}').read())\"`")
        else:
            lines.append(f"1. Read `{file_path}` and fix the syntax error described above")
            lines.append("2. Verify the file parses without errors")

        return "\n".join(lines)

    def _fix_from_test_failure(self, check: dict) -> str:
        """Generate fix instructions from a test suite failure."""
        output = check.get("output", check.get("error", ""))
        lines = ["### Test Suite Failure", "", "**Output (last 500 chars):**", "```", output[-500:], "```", ""]

        failed_tests = re.findall(r'FAILED (.+?)(?:\s|$)', output)
        if failed_tests:
            lines.append("**Failed tests:**")
            for t in failed_tests[:5]:
                lines.append(f"- `{t}`")
            lines.append("")
            lines.append("1. Read each failing test file to understand what's being tested")
            lines.append("2. Read the implementation file that the test exercises")
            lines.append("3. Fix the implementation to make the test pass")
            lines.append("4. Run `python3 -m pytest tests/ -x -q` to verify")
        else:
            lines.append("1. Run `python3 -m pytest tests/ -x --tb=long` to get detailed failure output")
            lines.append("2. Read the failing test and implementation")
            lines.append("3. Fix the implementation")
            lines.append("4. Re-run tests to verify")

        return "\n".join(lines)

    def _count_parent_chain(self, spec_id: str) -> int:
        """Count how many fix-spec ancestors this spec has.

        Reads dead_letter_specs.jsonl and pending_injections.jsonl to
        trace the parent_id chain. Returns chain length.
        """
        state_dir = config.project_state_dir(self.project_path)
        chain_length = 0
        current_id = spec_id

        parent_map: dict[str, str] = {}
        for fname in ["dead_letter_specs.jsonl", "pending_injections.jsonl"]:
            fpath = state_dir / fname
            if fpath.exists():
                for line in fpath.read_text().strip().split("\n"):
                    if not line.strip():
                        continue
                    try:
                        entry = json.loads(line)
                        spec = entry.get("spec", entry)
                        iid = spec.get("insight_id", "")
                        pid = spec.get("parent_id", "")
                        if iid and pid:
                            parent_map[iid] = pid
                    except json.JSONDecodeError:
                        continue

        visited: set[str] = set()
        while current_id in parent_map and current_id not in visited:
            visited.add(current_id)
            current_id = parent_map[current_id]
            chain_length += 1

        return chain_length
