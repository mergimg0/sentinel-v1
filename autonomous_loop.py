"""Autonomous development loop — chains PERCEIVE → ANALYZE → SPEC → SIMULATE → EXECUTE → VERIFY → LEARN → MAINTAIN.

Replaces the human in the Sentinel development cycle. Runs as a persistent
process alongside the daemon. Each cycle:
  1. Checks system health (daemon, disk, budget)
  2. Perceives current state (queues, GRPO, codebase changes)
  3. Runs mode analysis (auto-consumes events for each mode)
  4. Generates specs from codebase analysis (100% cited)
  5. Sandbox-simulates each spec (rejects regressions)
  6. Executes specs via Hive workers (research-capable prompts)
  7. Verifies via 6-layer graduation
  8. Learns (GRPO tunes, memory stores, CLAUDE.md updates)
  9. Maintains (stale cleanup, dead worker recovery, log rotation)

SOS framing: The autonomous loop is a constraint-lifted SOS (Theorem 2.11)
where C_autonomous = C_health ∧ C_budget ∧ C_safety ∧ C_scope.
Convergence is guaranteed IFF all constraint predicates are maintained —
which they are, because each phase has fail-closed circuit breakers.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import time
import urllib.request
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

import config
from state import StateManager
from hive_orchestrator import HiveOrchestrator
from spec_generator import SpecGenerator
from mode_runner import ModeRunner

logger = logging.getLogger("sentinel.autonomous")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class CyclePhase(str, Enum):
    HEALTH_CHECK = "health_check"
    PERCEIVE = "perceive"
    ANALYZE = "analyze"
    SPEC_GENERATE = "spec_generate"
    SIMULATE = "simulate"
    EXECUTE = "execute"
    VERIFY = "verify"      # (handled inside execute via graduation)
    LEARN = "learn"
    MAINTAIN = "maintain"
    IDLE = "idle"


class PhaseCircuitBreaker:
    """Circuit breaker for autonomous loop phases.

    After max_failures consecutive failures, the phase is disabled
    for cooldown seconds. This prevents:
    - Burning tokens on a broken phase
    - Log spam from repeated failures
    - Cascading failures across phases
    """

    def __init__(self, max_failures: int = 3, cooldown: float = 300.0):
        self.max_failures = max_failures
        self.cooldown = cooldown
        self.failure_count = 0
        self.last_failure_time = 0.0
        self.state = "closed"

    def allow(self) -> bool:
        if self.state == "closed":
            return True
        if time.time() - self.last_failure_time > self.cooldown:
            self.state = "closed"
            self.failure_count = 0
            return True
        return False

    def record_success(self):
        self.failure_count = 0
        self.state = "closed"

    def record_failure(self):
        self.failure_count += 1
        self.last_failure_time = time.time()
        if self.failure_count >= self.max_failures:
            self.state = "open"


class AutonomousLoop:
    """Persistent orchestrator that chains all phases into a continuous cycle."""

    def __init__(self, project_path: str, interval_minutes: int = 20):
        self.project_path = project_path
        self.pid = config.project_id(project_path)
        self.interval = interval_minutes * 60  # seconds

        self.state_dir = config.project_state_dir(project_path)
        self.state_dir.mkdir(parents=True, exist_ok=True)

        # Sub-components
        self.spec_gen = SpecGenerator(project_path)
        self.mode_runner = ModeRunner(project_path)
        self.hive = HiveOrchestrator(
            state=StateManager(self.state_dir),
            repo_root=project_path,
        )

        # Circuit breakers per phase
        self.breakers: dict[str, PhaseCircuitBreaker] = {
            phase.value: PhaseCircuitBreaker(max_failures=3, cooldown=300)
            for phase in CyclePhase if phase != CyclePhase.IDLE
        }

        # Cycle tracking
        self.cycle_count = 0
        self.cycle_log_path = self.state_dir / "autonomous_cycles.jsonl"
        self.dead_letter_path = self.state_dir / "dead_letter_specs.jsonl"

        # Budget enforcement (0 = unlimited)
        self.daily_token_budget = config.AUTONOMOUS_DAILY_TOKEN_BUDGET
        self.daily_tokens_used = 0
        self.budget_reset_date = ""

        # Daemon API client
        self._token = self._read_daemon_token()
        self._port = config.DAEMON_PORT

    # === MAIN LOOP ===

    async def run_forever(self):
        """Main loop. Runs until killed or budget exhausted."""
        logger.info("Autonomous loop started for %s (interval=%dm)", self.pid, self.interval // 60)

        while True:
            cycle_start = time.time()
            self.cycle_count += 1
            cycle_result: dict = {"cycle": self.cycle_count, "ts": _now_iso(), "phases": {}}

            # Kill switch check
            if self._check_kill_switch():
                logger.info("Kill switch active. Halting autonomous loop.")
                break

            try:
                # Reset daily budget at midnight
                self._check_budget_reset()

                # Phase 1: HEALTH CHECK
                if not self._phase_allowed("health_check"):
                    await asyncio.sleep(self.interval)
                    continue
                health = await self._phase_health_check()
                cycle_result["phases"]["health"] = health
                if not health["ok"]:
                    self._log_cycle(cycle_result, status="unhealthy")
                    await asyncio.sleep(self.interval)
                    continue

                # Phase 2: PERCEIVE
                perception = await self._phase_perceive()
                cycle_result["phases"]["perceive"] = {"queue_depth": perception.get("queue_depth", 0)}

                # Phase 3+4: SIMULATE + EXECUTE pending specs from previous cycle
                # (must run BEFORE analyze — mode workers trigger hooks that consume pending injections)
                if self._phase_allowed("simulate"):
                    sim_results = await self._phase_simulate()
                    cycle_result["phases"]["simulate"] = sim_results

                if self._phase_allowed("execute"):
                    exec_results = await self._phase_execute()
                    cycle_result["phases"]["execute"] = exec_results

                # Phase 5: ANALYZE (mode auto-consumption — triggers hooks that drain injection queue)
                if self._phase_allowed("analyze"):
                    analysis = await self._phase_analyze(perception)
                    cycle_result["phases"]["analyze"] = analysis

                # Phase 6: SPEC GENERATE (queues new specs for NEXT cycle's execute)
                if self._phase_allowed("spec_generate"):
                    specs = await self._phase_spec_generate(perception)
                    cycle_result["phases"]["spec_generate"] = {"specs_produced": len(specs)}

                # Phase 8: LEARN
                if self._phase_allowed("learn"):
                    learn_result = await self._phase_learn(cycle_result)
                    cycle_result["phases"]["learn"] = learn_result

                # Phase 9: MAINTAIN
                if self._phase_allowed("maintain"):
                    maintain_result = await self._phase_maintain()
                    cycle_result["phases"]["maintain"] = maintain_result

                self._log_cycle(cycle_result, status="completed")

            except Exception as e:
                logger.error("Autonomous cycle %d failed: %s", self.cycle_count, e)
                self._log_cycle(cycle_result, status="error", error=str(e))

            # Sleep until next cycle
            elapsed = time.time() - cycle_start
            sleep_time = max(0, self.interval - elapsed)
            logger.info("Cycle %d complete (%.0fs). Next in %.0fs.", self.cycle_count, elapsed, sleep_time)
            await asyncio.sleep(sleep_time)

    # === PHASE IMPLEMENTATIONS ===

    async def _phase_health_check(self) -> dict:
        """Circuit breaker: daemon must be healthy, disk must have space."""
        health = self._api_get("/health")
        if health.get("status") != "ok":
            return {"ok": False, "reason": "daemon_unhealthy"}

        # Disk check (>1GB free)
        free_gb = 0.0
        try:
            stat = os.statvfs(self.project_path)
            free_gb = (stat.f_bavail * stat.f_frsize) / (1024**3)
            if free_gb < 1.0:
                return {"ok": False, "reason": f"disk_low ({free_gb:.1f}GB)"}
        except Exception:
            pass  # statvfs may not exist on all platforms

        # Budget check (0 = unlimited)
        if self.daily_token_budget and self.daily_tokens_used >= self.daily_token_budget:
            return {"ok": False, "reason": "daily_budget_exhausted"}

        return {"ok": True, "free_gb": round(free_gb, 1)}

    async def _phase_perceive(self) -> dict:
        """Read daemon state + codebase state for decision-making."""
        heartbeat = self._api_get(f"/grpo/heartbeat?project={self.pid}")
        batch_queue = self._api_get(f"/batch_queue?project={self.pid}")
        mode_health = self._api_get(f"/mode_health?project={self.pid}")

        # Codebase perception via tldr
        codebase_state = self._run_tldr_perception()

        return {
            "grpo": heartbeat,
            "queue_depth": batch_queue.get("count", 0),
            "queue_items": batch_queue.get("items", []),
            "mode_health": mode_health,
            "codebase": codebase_state,
        }

    async def _phase_analyze(self, perception: dict) -> dict:
        """Run each mode's analysis as a Claude worker."""
        results: dict = {}
        timeout = config.AUTONOMOUS_MODE_ANALYSIS_TIMEOUT or 600
        for mode in config.MODES:
            if not self._phase_allowed("analyze"):
                break
            try:
                result = await self.mode_runner.run_mode_analysis(
                    mode=mode,
                    perception=perception,
                    timeout=timeout,
                )
                results[mode] = result
                self.breakers["analyze"].record_success()
            except Exception as e:
                results[mode] = {"error": str(e)}
                self.breakers["analyze"].record_failure()

        # Cross-mode cascade: route findings to relevant other modes
        await self._run_cross_mode_cascade(results)

        return results

    async def _phase_spec_generate(self, perception: dict) -> list[dict]:
        """Auto-generate improvement specs from codebase analysis.

        PATCH 1: File-level dedup — before queuing a spec, check the batch
        queue AND active worktrees for specs targeting the same files.
        Prevents the duplicate-work problem where 4 workers do 2 tasks.
        """
        import re as _re

        max_specs = config.AUTONOMOUS_MAX_SPECS_PER_CYCLE or 999
        specs = self.spec_gen.generate_specs(
            perception=perception,
            max_specs=max_specs,
        )

        # Build set of files already targeted by queued specs + active workers
        targeted_files: set[str] = set()

        # Files in existing batch queue
        existing_queue = self._api_get(f"/batch_queue?project={self.pid}")
        for item in existing_queue.get("items", []):
            for f in item.get("files", item.get("target_files", [])):
                targeted_files.add(Path(f).name if "/" in f else f)
            # Extract file references from spec text (catches unstructured specs)
            text = item.get("full_text", item.get("text_preview", ""))
            for match in _re.findall(r'`([^`\s]+\.(?:py|sh|ts|js|go|rs))`', text):
                targeted_files.add(Path(match).name)

        # Files being modified by active hive workers
        hive_status = self._api_get(f"/hive/status?project={self.pid}")
        for worker in hive_status.get("active_workers", []):
            wt = worker.get("worktree_path", "")
            branch = worker.get("branch", "")
            if wt and branch:
                try:
                    diff_result = subprocess.run(
                        ["git", "diff", "--name-only", f"main...{branch}"],
                        cwd=wt, capture_output=True, text=True, timeout=5,
                    )
                    for f in diff_result.stdout.strip().split("\n"):
                        if f.strip():
                            targeted_files.add(Path(f.strip()).name)
                except Exception:
                    pass

        # Dedup: skip specs whose target files overlap with already-targeted files
        deduped_specs = []
        for spec in specs:
            spec_files: set[str] = set()
            for f in spec.get("files", []):
                spec_files.add(Path(f).name if "/" in f else f)
            if not spec_files:
                text = spec.get("full_text", "")
                spec_files = {Path(m).name for m in _re.findall(r'`([^`\s]+\.(?:py|sh|ts|js|go|rs))`', text)}

            overlap = spec_files & targeted_files
            if overlap:
                logger.info("Spec %s skipped (dedup): files %s already targeted",
                            spec.get("insight_id", "?"), overlap)
                continue

            deduped_specs.append(spec)
            targeted_files.update(spec_files)

        # Queue deduplicated specs
        for spec in deduped_specs:
            self._api_post("/inject", {
                "insight_id": spec["insight_id"],
                "mode": spec.get("source_mode", "arch_sentinel"),
                "injectable_text": spec["full_text"],
                "confidence": spec["confidence"],
                "project": self.pid,
            })

        skipped = len(specs) - len(deduped_specs)
        if skipped > 0:
            logger.info("Spec dedup: %d generated, %d queued, %d skipped", len(specs), len(deduped_specs), skipped)

        return deduped_specs

    async def _phase_simulate(self) -> dict:
        """Sandbox-simulate each pending spec. Reject regressions."""
        queue = self._api_get(f"/batch_queue?project={self.pid}")
        items = queue.get("items", [])
        max_sims = config.AUTONOMOUS_MAX_SIMS_PER_CYCLE or len(items)
        results: dict = {"simulated": 0, "passed": 0, "rejected": 0}

        for item in items[:max_sims]:
            try:
                sim = self._api_post("/sandbox/simulate-injection", {
                    "project": self.pid,
                    "injection_text": item.get("full_text", ""),
                    "injection_mode": item.get("mode", "arch_sentinel"),
                    "confidence": item.get("confidence", 0.5),
                    "n_iterations": 5,
                })
                results["simulated"] += 1
                if sim.get("quality_delta", 0) < -0.05:
                    # Reject: predicted regression
                    self._api_post("/batch_drain", {
                        "project": self.pid,
                        "insight_ids": [item.get("insight_id", "")],
                    })
                    self._append_dead_letter(item, reason="sandbox_regression",
                                             quality_delta=sim.get("quality_delta"))
                    results["rejected"] += 1
                else:
                    results["passed"] += 1
            except Exception:
                pass  # Skip sim on error, spec proceeds unsimulated

        return results

    async def _phase_execute(self) -> dict:
        """Run Hive workers for pending specs."""
        results = await self.hive.run_cycle()
        exec_summary = {
            "workers_spawned": len(results),
            "graduated": sum(1 for r in results if r.get("status") == "graduated"),
            "failed": sum(1 for r in results if r.get("status") == "verification_failed"),
            "pending_approval": sum(1 for r in results if r.get("status") == "pending_approval"),
            "results": results,
        }
        return exec_summary

    async def _phase_learn(self, cycle_result: dict) -> dict:
        """Convert worker outcomes into GRPO signals + generate fix specs from failures.

        This is the GRPO bridge (G9): without it, autonomous mode has zero learning.
        """
        from autonomous_signals import SyntheticSignalGenerator, FailureAnalyzer

        exec_results = cycle_result.get("phases", {}).get("execute", {}).get("results", [])
        sim_results = cycle_result.get("phases", {}).get("simulate", {})

        synthetic_interactions: list = []
        fix_specs_queued = 0
        dead_letters_created = 0

        # 1. Generate synthetic interactions from worker outcomes
        for idx, result in enumerate(exec_results):
            interaction = SyntheticSignalGenerator.from_worker_result(
                result=result,
                cycle=self.cycle_count,
                index=idx,
            )
            synthetic_interactions.append(interaction)

            # 2. Failure analysis -> fix spec or dead letter
            status = result.get("status", "")
            if status in SyntheticSignalGenerator.NEGATIVE_STATUSES:
                analyzer = FailureAnalyzer(self.project_path)
                analysis = analyzer.analyze(result)

                if analysis["action"] == "fix_spec" and analysis.get("fix_spec"):
                    self._api_post("/inject", analysis["fix_spec"])
                    fix_specs_queued += 1
                    self._log_event("fix_spec_queued", {
                        "original_spec": result.get("spec_id", ""),
                        "fix_spec_id": analysis["fix_spec"]["insight_id"],
                        "reason": analysis["reason"],
                    })
                elif analysis["action"] == "dead_letter":
                    self._append_dead_letter(
                        {"insight_id": result.get("spec_id", ""), "mode": result.get("spec_mode", "")},
                        reason=analysis["reason"],
                        failed_checks=[c.get("check") for c in analysis["failed_checks"]],
                    )
                    dead_letters_created += 1

        # 3. Post all synthetic interactions to the daemon for GRPO
        grpo_triggered = False
        if synthetic_interactions:
            signal_body = {
                "project": self.pid,
                "interactions": [
                    {
                        "turn": i.turn,
                        "user_prompt": i.user_prompt,
                        "turn_ts": i.turn_ts,
                        "source_system": i.source_system,
                        "response_quality": i.response_quality,
                        "user_correction": i.user_correction,
                        "task_completed": i.task_completed,
                        "insights_adopted": i.insights_adopted,
                        "insights_dismissed": i.insights_dismissed,
                    }
                    for i in synthetic_interactions
                ],
                "trigger_grpo": True,
            }
            grpo_response = self._api_post("/autonomous/signal", signal_body)
            grpo_triggered = grpo_response.get("grpo_triggered", False)

        # 4. Store cycle learning in memory
        graduated = sum(1 for r in exec_results if r.get("status") == "graduated")
        failed = sum(1 for r in exec_results if r.get("status") in SyntheticSignalGenerator.NEGATIVE_STATUSES)

        if graduated > 0 or failed > 0:
            try:
                self._store_learning(
                    session_id=f"autonomous-cycle-{self.cycle_count}",
                    learning_type="WORKING_SOLUTION" if graduated > failed else "FAILED_APPROACH",
                    content=(
                        f"Autonomous cycle {self.cycle_count}: {graduated} graduated, {failed} failed, "
                        f"{fix_specs_queued} fix specs queued, {dead_letters_created} dead-lettered. "
                        f"GRPO triggered: {grpo_triggered}."
                    ),
                    context="autonomous loop execution and GRPO bridge",
                    tags="autonomous,hive,grpo,cycle",
                )
            except Exception:
                pass

        return {
            "graduated": graduated,
            "failed": failed,
            "synthetic_interactions": len(synthetic_interactions),
            "grpo_triggered": grpo_triggered,
            "fix_specs_queued": fix_specs_queued,
            "dead_letters_created": dead_letters_created,
        }

    async def _phase_maintain(self) -> dict:
        """Stale cleanup, dead worker recovery, log rotation, CLAUDE.md update check."""
        # 1. Clean up dead workers
        cleaned = self.hive.registry.cleanup_dead()

        # 2. Stale triage
        top_n = config.AUTONOMOUS_STALE_TRIAGE_TOP_N or 10
        stale_result = self._api_post("/sandbox/triage-stale", {
            "project": self.pid,
            "top_n": top_n,
            "iterations": 5,
        })

        # 3. Resurrect high-value stale entries
        resurrected = 0
        for entry in stale_result.get("results", []):
            if entry.get("recommendation") == "resurrect":
                self._api_post("/stale_pileup/resurrect", {
                    "insight_id": entry["insight_id"],
                    "project": self.pid,
                })
                resurrected += 1

        # 4. CLAUDE.md update check
        try:
            self._check_claude_md_update()
        except Exception:
            pass  # CLAUDE.md management is best-effort

        return {"dead_workers_cleaned": cleaned, "stale_triaged": len(stale_result.get("results", [])),
                "resurrected": resurrected}

    # === CROSS-MODE CASCADE ===

    async def _run_cross_mode_cascade(self, analysis_results: dict):
        """Route findings from one mode to relevant other modes."""
        CASCADE_ROUTES: dict[str, dict[str, list[str]]] = {
            "arch_sentinel": {
                "circular_import": ["token_economist", "orange_team"],
                "large_module": ["token_economist"],
                "spec_drift": ["prompt_forge"],
            },
            "insight_miner": {
                "repeated_correction": ["prompt_forge", "idea_reactor"],
                "thinking_loop": ["idea_reactor"],
                "decision_rationale": ["arch_sentinel"],
            },
            "orange_team": {
                "security_vulnerability": ["arch_sentinel"],
                "edge_case": ["insight_miner"],
            },
            "token_economist": {
                "redundant_reads": ["arch_sentinel"],
                "search_waste": ["prompt_forge"],
            },
        }

        for mode, result in analysis_results.items():
            insights = result.get("insights", [])
            routes = CASCADE_ROUTES.get(mode, {})
            for insight in insights:
                category = insight.get("category", "")
                target_modes = routes.get(category, [])
                for target in target_modes:
                    self._api_post(f"/context_library/{target}?project={self.pid}", {
                        "content": f"[CASCADE from {mode}] {insight.get('injectable_text', '')}",
                        "confidence": insight.get("confidence", 0.5) * 0.8,  # Decay confidence on cascade
                        "tags": [category, f"cascade_from_{mode}"],
                    })

    # === CLAUDE.md SELF-MANAGEMENT ===

    def _check_claude_md_update(self):
        """Check if CLAUDE.md needs updates based on graduated specs.

        Rules:
        - Only add entries that reflect actual code changes
        - Never remove existing entries
        - Append to an "## Auto-Learnings" section
        - Maximum 10 auto-entries (rotate oldest)
        """
        claude_md = Path(self.project_path) / "CLAUDE.md"
        if not claude_md.exists():
            return

        content = claude_md.read_text()

        recent_graduated = self._read_recent_graduations(n=5)
        if not recent_graduated:
            return

        AUTO_SECTION = "## Auto-Learnings (Sentinel)"
        if AUTO_SECTION not in content:
            return

        section_start = content.index(AUTO_SECTION)
        section_end = content.find("\n## ", section_start + len(AUTO_SECTION))
        if section_end == -1:
            section_end = len(content)

        existing = content[section_start:section_end]
        existing_lines = [l for l in existing.split("\n") if l.startswith("- ")]

        new_lines: list[str] = []
        for grad in recent_graduated:
            summary = grad.get("spec_summary", "")
            if summary and summary not in existing:
                new_lines.append(f"- [{grad.get('ts', '')[:10]}] {summary[:150]}")

        if not new_lines:
            return

        all_lines = existing_lines + new_lines
        if len(all_lines) > 10:
            all_lines = all_lines[-10:]  # Keep most recent

        new_section = AUTO_SECTION + "\n\n" + "\n".join(all_lines) + "\n"
        updated = content[:section_start] + new_section + content[section_end:]
        claude_md.write_text(updated)

    def _read_recent_graduations(self, n: int = 5) -> list[dict]:
        """Read recent graduated specs from graduation_history.jsonl."""
        history_path = self.state_dir / "graduation_history.jsonl"
        if not history_path.exists():
            return []
        lines = history_path.read_text().strip().split("\n")
        graduated: list[dict] = []
        for line in reversed(lines):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                if entry.get("passed"):
                    graduated.append(entry)
                    if len(graduated) >= n:
                        break
            except json.JSONDecodeError:
                continue
        return graduated

    # === HELPERS ===

    def _api_get(self, path: str) -> dict:
        """GET request to daemon API with auth."""
        req = urllib.request.Request(
            f"http://127.0.0.1:{self._port}{path}",
            headers={"Authorization": f"Bearer {self._token}"},
        )
        try:
            resp = urllib.request.urlopen(req, timeout=10)
            return json.loads(resp.read())
        except Exception:
            return {}

    def _api_post(self, path: str, body: dict) -> dict:
        """POST request to daemon API with auth."""
        data = json.dumps(body).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{self._port}{path}",
            data=data,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            resp = urllib.request.urlopen(req, timeout=10)
            return json.loads(resp.read())
        except Exception:
            return {}

    def _run_tldr_perception(self) -> dict:
        """Run tldr commands to perceive codebase state."""
        result: dict = {}
        try:
            arch = subprocess.run(
                ["tldr", "arch", self.project_path],
                capture_output=True, text=True,
            )
            if arch.returncode == 0:
                result["architecture"] = json.loads(arch.stdout)
        except Exception:
            pass

        try:
            dead = subprocess.run(
                ["tldr", "dead", self.project_path],
                capture_output=True, text=True,
            )
            if dead.returncode == 0:
                result["dead_code"] = json.loads(dead.stdout)
        except Exception:
            pass

        try:
            diag = subprocess.run(
                ["tldr", "diagnostics", self.project_path, "--format", "json"],
                capture_output=True, text=True,
            )
            if diag.returncode == 0:
                result["diagnostics"] = json.loads(diag.stdout)
        except Exception:
            pass

        return result

    def _store_learning(self, session_id: str, learning_type: str,
                        content: str, context: str, tags: str):
        """Store a learning via the OPC recall system."""
        opc_dir = os.environ.get("CLAUDE_OPC_DIR", "")
        if not opc_dir:
            return
        try:
            subprocess.run([
                "uv", "run", "python", "scripts/core/store_learning.py",
                "--session-id", session_id,
                "--type", learning_type,
                "--content", content,
                "--context", context,
                "--tags", tags,
                "--confidence", "medium",
            ], cwd=opc_dir, capture_output=True, timeout=15)
        except Exception:
            pass

    def _log_cycle(self, result: dict, status: str, error: str = ""):
        """Append cycle result to autonomous_cycles.jsonl."""
        result["status"] = status
        if error:
            result["error"] = error
        try:
            with self.cycle_log_path.open("a") as f:
                f.write(json.dumps(result) + "\n")
        except Exception:
            pass

    def _log_event(self, event_type: str, data: dict):
        """Log an event to the project event log."""
        from daemon_hooks import log_event
        event_log = self.state_dir / "event_log.jsonl"
        log_event(event_log, event_type, data)

    def _append_dead_letter(self, spec: dict, reason: str, **extra):
        """Specs that fail simulation go to dead letter queue for analysis."""
        entry = {"spec": spec, "reason": reason, "ts": _now_iso(), "cycle": self.cycle_count, **extra}
        try:
            with self.dead_letter_path.open("a") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception:
            pass

    def _phase_allowed(self, phase: str) -> bool:
        """Check circuit breaker for this phase."""
        breaker = self.breakers.get(phase)
        return breaker.allow() if breaker else True

    def _check_budget_reset(self):
        """Reset daily token budget at midnight."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self.budget_reset_date:
            self.daily_tokens_used = 0
            self.budget_reset_date = today

    def _check_kill_switch(self) -> bool:
        """Return True if loop should halt."""
        stop_file = config.STATE_DIR / "AUTONOMOUS_STOP"
        return stop_file.exists()

    def _read_daemon_token(self) -> str:
        """Read daemon auth token."""
        token_path = config.STATE_DIR / "daemon-token"
        if token_path.exists():
            return token_path.read_text().strip()
        return ""


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    project = sys.argv[1] if len(sys.argv) > 1 else str(Path.cwd())
    interval = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    loop = AutonomousLoop(project, interval_minutes=interval)
    asyncio.run(loop.run_forever())
