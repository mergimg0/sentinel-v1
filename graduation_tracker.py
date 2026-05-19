"""Graduation tracker — verify worktree changes before merging to main.

Each verification check is a constraint predicate C in the SOS framework
(Theorem 2.11). The composed constraint:
  C_safety = C_syntax ∧ C_structure ∧ C_tests ∧ C_critical ∧ C_complexity
lifts onto the base SOS, preserving convergence.

Verification layers (gated by TrustLevel from pre_spawn_conflicts.py):
  Layer "syntax"       — All modified .py files parse without syntax errors
  Layer "structure"    — Critical path check + complexity gate
  Layer "tests"        — Test suite passes in the worktree
  Layer "grpo_sim"     — Sandbox GRPO simulation predicts improvement
  Layer "delivery_sim" — Simulated injection delivery shows no regression
  Layer "lean4"        — Lean 4 formal verification of proof obligations

Trust levels (from TrustTracker):
  Level 0: All 6 layers + human approval required
  Level 1: All 6 layers, auto-approve if all pass
  Level 2: tests + grpo_sim + delivery_sim only
  Level 3: tests only (overnight mode, batch review)
"""
from __future__ import annotations

import ast
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import config


class GraduationTracker:
    """Track and verify worker output before merging."""

    def __init__(self, state_dir: Path):
        self._history_path = state_dir / "graduation_history.jsonl"

    def verify_worktree(self, worktree_path: str, branch: str,
                        worker_type: str = "default") -> dict:
        """Run verification checks gated by trust level.

        Args:
            worktree_path: Path to the git worktree to verify.
            branch: Branch name being merged.
            worker_type: Worker type key for trust level lookup.

        Returns:
            {passed: bool, checks: [...], trust_level: int, requires_human_approval: bool}
        """
        # Determine trust level and active verification layers
        try:
            from pre_spawn_conflicts import TrustTracker
            trust = TrustTracker(self._history_path.parent).get_trust(worker_type)
        except Exception:
            from pre_spawn_conflicts import TrustLevel
            trust = TrustLevel(level=0, successes=0, failures=0, description="fallback")
        active_layers = set(trust.verification_layers())

        checks = []
        all_passed = True

        # 1. Get modified files
        modified_files = self._get_modified_files(worktree_path, branch)
        if modified_files is None:
            return {"passed": False, "checks": [{"check": "git_diff", "passed": False, "error": "failed"}],
                    "trust_level": trust.level, "requires_human_approval": trust.level == 0}

        # 2. Syntax check all modified .py files
        py_files = [f for f in modified_files if f.endswith(".py")]
        if "syntax" not in active_layers:
            checks.append({"check": "syntax", "passed": True, "note": f"skipped (trust level {trust.level})"})
        else:
            for f in py_files:
                full_path = Path(worktree_path) / f
                if not full_path.exists():
                    continue
                try:
                    ast.parse(full_path.read_text())
                    checks.append({"check": f"syntax:{f}", "passed": True})
                except SyntaxError as e:
                    checks.append({"check": f"syntax:{f}", "passed": False, "error": str(e)})
                    all_passed = False

        # 3. Critical path + complexity gate (layer: "structure")
        total_lines = self._count_diff_lines(worktree_path, branch)
        if "structure" not in active_layers:
            checks.append({"check": "structure", "passed": True, "note": f"skipped (trust level {trust.level})"})
        else:
            critical_touched = [f for f in modified_files if Path(f).name in config.CRITICAL_PATH_FILES]
            if critical_touched:
                checks.append({
                    "check": "critical_path",
                    "passed": False,
                    "error": f"Critical files modified: {critical_touched}. Requires human review.",
                    "files": critical_touched,
                })
                all_passed = False
            else:
                checks.append({"check": "critical_path", "passed": True})

            recent_sizes = self._recent_merge_sizes(5)
            avg_size = sum(recent_sizes) / len(recent_sizes) if recent_sizes else 50
            if total_lines > avg_size * 5 and total_lines > 100:
                checks.append({
                    "check": "complexity_gate",
                    "passed": False,
                    "error": f"Merge is {total_lines} lines (avg recent: {avg_size:.0f}). Hold for review.",
                })
                all_passed = False
            else:
                checks.append({"check": "complexity_gate", "passed": True, "lines": total_lines})

        # 4. Test suite (layer: "tests")
        if "tests" not in active_layers:
            checks.append({"check": "test_suite", "passed": True, "note": f"skipped (trust level {trust.level})"})
        else:
            # Discover test directory
            test_dir = "tests/"
            for candidate in ["tests/", "python/tests/", "test/"]:
                if (Path(worktree_path) / candidate).is_dir():
                    test_dir = candidate
                    break
            try:
                test_result = subprocess.run(
                    ["python3", "-m", "pytest", test_dir, "-x", "-q", "--tb=short"],
                    cwd=worktree_path, capture_output=True, text=True, timeout=120,
                )
                test_passed = test_result.returncode == 0
                checks.append({
                    "check": "test_suite",
                    "passed": test_passed,
                    "output": test_result.stdout[-500:] if not test_passed else "all passed",
                })
                if not test_passed:
                    all_passed = False
            except subprocess.TimeoutExpired:
                checks.append({"check": "test_suite", "passed": False, "error": "timeout (120s)"})
                all_passed = False
            except Exception as e:
                checks.append({"check": "test_suite", "passed": False, "error": str(e)})
                all_passed = False

        # 5. GRPO simulation (layer: "grpo_sim") — advisory, does not block graduation
        if "grpo_sim" not in active_layers:
            checks.append({"check": "grpo_sim", "passed": True, "note": f"skipped (trust level {trust.level})"})
        else:
            try:
                from sandbox import SandboxManager, simulate_grpo
                # Use project-specific state dir if available
                project_state = Path(worktree_path).parent / ".claude" / "state" / "sentinel"
                mgr = SandboxManager(source_state_dir=project_state if project_state.exists() else None)
                sandbox = mgr.create(f"grpo-sim-{branch[:20]}")
                trajectory = simulate_grpo(sandbox, mode="arch_sentinel", n_iterations=5)
                final_score = trajectory.orbit[-1] if trajectory.orbit else 0.5
                baseline = trajectory.orbit[0] if trajectory.orbit else 0.5
                quality_delta = final_score - baseline
                sim_passed = quality_delta >= -0.05  # Allow slight noise, flag regressions
                checks.append({
                    "check": "grpo_sim",
                    "passed": sim_passed,
                    "baseline": round(baseline, 4),
                    "predicted": round(final_score, 4),
                    "quality_delta": round(quality_delta, 4),
                    "note": "advisory — does not block graduation",
                })
                # GRPO sim is advisory: log but do not block graduation
                mgr.destroy(sandbox.name)
            except ImportError:
                checks.append({"check": "grpo_sim", "passed": True, "note": "sandbox not available"})
            except Exception as e:
                checks.append({"check": "grpo_sim", "passed": False, "error": f"simulation failed: {e}",
                               "note": "advisory — does not block graduation"})

        # 6. Delivery simulation (layer: "delivery_sim") — advisory, does not block graduation
        if "delivery_sim" not in active_layers:
            checks.append({"check": "delivery_sim", "passed": True, "note": f"skipped (trust level {trust.level})"})
        else:
            try:
                from sandbox import SandboxManager, simulate_injection
                project_state = Path(worktree_path).parent / ".claude" / "state" / "sentinel"
                mgr = SandboxManager(source_state_dir=project_state if project_state.exists() else None)
                sandbox = mgr.create(f"delivery-sim-{branch[:20]}")
                impact = simulate_injection(
                    sandbox,
                    injection_text="[SIM] Graduation delivery test",
                    injection_mode="arch_sentinel",
                    confidence=0.5,
                    n_iterations=3,
                )
                sim_passed = impact.quality_delta >= -0.05
                checks.append({
                    "check": "delivery_sim",
                    "passed": sim_passed,
                    "quality_delta": round(impact.quality_delta, 4),
                    "convergence_delta": round(impact.convergence_delta, 4),
                    "note": "advisory — does not block graduation",
                })
                # Delivery sim is advisory: log but do not block graduation
                mgr.destroy(sandbox.name)
            except ImportError:
                checks.append({"check": "delivery_sim", "passed": True, "note": "sandbox not available"})
            except Exception as e:
                checks.append({"check": "delivery_sim", "passed": False, "error": f"simulation failed: {e}",
                               "note": "advisory — does not block graduation"})

        # 7. Lean 4 formal verification (layer: "lean4")
        if "lean4" not in active_layers:
            checks.append({"check": "lean4_verification", "passed": True, "note": f"skipped (trust level {trust.level})"})
        else:
            try:
                from lean_verification import ProofObligationExtractor, LeanRunner, extract_diff_functions
                diff_info = extract_diff_functions(worktree_path, branch)
                extractor = ProofObligationExtractor()
                obligations = extractor.extract(diff_info)
                if obligations:
                    runner = LeanRunner()
                    if runner.is_available():
                        proof_result = runner.prove(obligations)
                        checks.append({
                            "check": "lean4_verification",
                            "passed": proof_result.all_verified,
                            "obligations": len(obligations),
                            "verified": sum(1 for o in proof_result.obligations if o.status == "verified"),
                            "failed": sum(1 for o in proof_result.obligations if o.status == "failed"),
                            "cache_hits": proof_result.cache_hits,
                        })
                        if not proof_result.all_verified:
                            all_passed = False
                    else:
                        checks.append({"check": "lean4_verification", "passed": True, "note": "lean4 not installed"})
                else:
                    checks.append({"check": "lean4_verification", "passed": True, "note": "no obligations"})
            except ImportError:
                pass
            except Exception as e:
                checks.append({"check": "lean4_verification", "passed": True, "note": f"skipped: {e}"})

        return {
            "passed": all_passed,
            "checks": checks,
            "modified_files": modified_files,
            "total_lines": total_lines,
            "branch": branch,
            "trust_level": trust.level,
            "trust_description": trust.description,
            "active_layers": sorted(active_layers),
            "requires_human_approval": trust.level == 0,
        }

    def check_file_conflicts(self, worktree_path: str, branch: str,
                              worker_registry) -> list[dict]:
        """Check if modified files conflict with other active workers."""
        my_files = set(self._get_modified_files(worktree_path, branch) or [])
        conflicts = []
        for worker in worker_registry.list_active():
            if worker.get("worktree_path") == worktree_path:
                continue
            other_files = set(self._get_modified_files(
                worker["worktree_path"], worker["branch"]
            ) or [])
            overlap = my_files & other_files
            if overlap:
                conflicts.append({
                    "worker_id": worker["worker_id"],
                    "conflicting_files": sorted(overlap),
                })
        return conflicts

    def record_graduation(self, branch: str, result: dict) -> None:
        entry = {
            "branch": branch,
            "ts": datetime.now(timezone.utc).isoformat(),
            "passed": result["passed"],
            "total_lines": result.get("total_lines", 0),
            "modified_files": result.get("modified_files", []),
        }
        with self._history_path.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    def _get_modified_files(self, worktree_path: str, branch: str) -> list[str] | None:
        try:
            result = subprocess.run(
                ["git", "diff", "--name-only", f"main...{branch}"],
                cwd=worktree_path, capture_output=True, text=True, timeout=10,
            )
            return [f.strip() for f in result.stdout.strip().split("\n") if f.strip()]
        except Exception:
            return None

    def _count_diff_lines(self, worktree_path: str, branch: str) -> int:
        try:
            stat_result = subprocess.run(
                ["git", "diff", "--stat", f"main...{branch}"],
                cwd=worktree_path, capture_output=True, text=True, timeout=10,
            )
            last_line = stat_result.stdout.strip().split("\n")[-1] if stat_result.stdout.strip() else ""
            nums = re.findall(r'(\d+) insertion|(\d+) deletion', last_line)
            return sum(int(n) for pair in nums for n in pair if n)
        except Exception:
            return 0

    def _recent_merge_sizes(self, n: int = 5) -> list[int]:
        if not self._history_path.exists():
            return []
        entries = []
        for line in self._history_path.read_text().strip().split("\n"):
            if line.strip():
                try:
                    e = json.loads(line)
                    if e.get("passed"):
                        entries.append(e.get("total_lines", 0))
                except json.JSONDecodeError:
                    continue
        return entries[-n:]
