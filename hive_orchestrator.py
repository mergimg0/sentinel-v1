"""Hive Orchestrator — autonomous multi-worker coordination as constraint-lifted SOS.

Maps to AReaL's async GRPO construction (Gashi 2026, Section 5.8):
  S_hive = constraintLift(constraintLift(S_GRPO, C_stale), C_safety)
where C_safety = C_token ∧ C_conflict ∧ C_critical ∧ C_test.

Workers are async rollout instances (analogous to AReaL rollout workers).
Convergence of the hive follows from Theorem 2.11 applied once per constraint.

Perceive-Decide-Act loop:
1. PERCEIVE: Read daemon state (health, queue, GRPO, tipping)
2. DECIDE: Select highest-priority spec + route type
3. ACT: Spawn worker in git worktree, monitor, graduate

Workers are Claude CLI instances in isolated worktrees.
Each worker executes one spec from the batch queue.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import config
from worker_registry import WorkerRegistry
from graduation_tracker import GraduationTracker
from state import StateManager

logger = logging.getLogger("sentinel.hive")

MAX_CONCURRENT_WORKERS = 3
WORKER_POLL_INTERVAL = 30


class HiveOrchestrator:
    """Autonomous multi-worker coordination."""

    def __init__(self, state: StateManager, repo_root: str):
        self.state = state
        self.repo_root = Path(repo_root)
        self.registry = WorkerRegistry(state.state_dir)
        self.graduation = GraduationTracker(state.state_dir)
        self._preflight_done = False
        # Gap 3: Shadow registry for crash recovery
        from shadow_registry import ShadowRegistry
        self.shadow = ShadowRegistry(state.state_dir)

    # === PERCEIVE ===

    def perceive(self) -> dict:
        """Read system state for decision-making."""
        import urllib.request
        token_path = config.STATE_DIR / "daemon-token"
        token = token_path.read_text().strip() if token_path.exists() else ""
        port = config.DAEMON_PORT

        def _get(path):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                headers={"Authorization": f"Bearer {token}"},
            )
            try:
                return json.loads(urllib.request.urlopen(req, timeout=5).read())
            except Exception:
                return {}

        pid = config.project_id(str(self.repo_root))
        return {
            "health": _get("/health"),
            "heartbeat": _get(f"/grpo/heartbeat?project={pid}"),
            "batch_queue": _get(f"/batch_queue?project={pid}"),
            "mode_health": _get(f"/mode_health?project={pid}"),
            "active_workers": self.registry.list_active(),
            "budget_remaining": self.registry.budget_remaining(),
        }

    # === DECIDE ===

    def decide(self, perception: dict) -> dict | None:
        """Select next action based on perceived state."""
        # Circuit breaker A: daemon must be healthy
        if perception.get("health", {}).get("status") != "ok":
            logger.warning("Hive: daemon unhealthy — pausing")
            return None

        # Budget check
        if not self.registry.can_spawn():
            logger.info("Hive: token budget exhausted")
            return None

        # Concurrency check
        if len(perception.get("active_workers", [])) >= MAX_CONCURRENT_WORKERS:
            logger.debug("Hive: max concurrent workers reached")
            return None

        # Select highest-priority spec from batch queue
        items = perception.get("batch_queue", {}).get("items", [])
        if not items:
            return None

        # Gap 1: Pre-spawn conflict detection + PATCH 3: semantic conflict detection
        try:
            from pre_spawn_conflicts import pre_spawn_conflict_check
            active = perception.get("active_workers", [])
            for spec in items:
                spec_files = spec.get("files", spec.get("target_files", []))
                spec_text = spec.get("full_text", spec.get("text_preview", ""))

                # File overlap check (existing)
                if spec_files and active:
                    conflict = pre_spawn_conflict_check(spec_files, active)
                    if conflict.has_conflicts:
                        logger.warning("Hive: skipping %s — file conflicts: %s",
                                       spec.get("insight_id", "?"), conflict.direct_conflicts)
                        continue

                # PATCH 3: Semantic conflict — detect delete-vs-refactor on same file
                semantic_conflict = False
                spec_lower = spec_text.lower()
                spec_is_deletion = any(w in spec_lower for w in [
                    "remove", "delete", "dead code", "unused", "unreachable",
                ])
                spec_is_refactor = any(w in spec_lower for w in [
                    "refactor", "improve", "enhance", "restructure", "split",
                ])

                # Extract file basenames from this spec
                import re as _re
                spec_basenames = set()
                for f in spec_files:
                    spec_basenames.add(Path(f).name if "/" in f else f)
                for m in _re.findall(r'`([^`\s]+\.(?:py|sh|ts|js))`', spec_text):
                    spec_basenames.add(Path(m).name)

                for worker in active:
                    wt = worker.get("worktree_path", "")
                    br = worker.get("branch", "")
                    if not wt or not br:
                        continue

                    # Get files the active worker is modifying
                    try:
                        diff_out = subprocess.run(
                            ["git", "diff", "--name-only", f"main...{br}"],
                            cwd=wt, capture_output=True, text=True, timeout=5,
                        )
                        worker_basenames = {
                            Path(f.strip()).name for f in diff_out.stdout.strip().split("\n") if f.strip()
                        }
                    except Exception:
                        worker_basenames = set()

                    file_overlap = spec_basenames & worker_basenames
                    if not file_overlap:
                        continue

                    # Same files touched — check for semantic conflict
                    # Read the worker's spec text if available in registry
                    worker_spec_text = worker.get("spec_text", "").lower()
                    if not worker_spec_text:
                        # Infer from branch/changes: if worker has deletions, assume deletion intent
                        try:
                            stat_out = subprocess.run(
                                ["git", "diff", "--stat", f"main...{br}"],
                                cwd=wt, capture_output=True, text=True, timeout=5,
                            )
                            worker_has_deletions = "deletion" in stat_out.stdout and "insertion" not in stat_out.stdout
                        except Exception:
                            worker_has_deletions = False
                    else:
                        worker_has_deletions = any(w in worker_spec_text for w in ["remove", "delete", "dead code"])

                    worker_is_refactor = bool(worker_spec_text) and any(
                        w in worker_spec_text for w in ["refactor", "improve", "enhance"]
                    )

                    # Conflict: one deletes, other refactors same file
                    if (spec_is_deletion and worker_is_refactor) or (spec_is_refactor and worker_has_deletions):
                        logger.warning(
                            "Hive: skipping %s — semantic conflict with %s on files %s (delete vs refactor)",
                            spec.get("insight_id", "?"), worker.get("worker_id", "?"), file_overlap,
                        )
                        semantic_conflict = True
                        break

                    # Conflict: both delete same file (duplicate work)
                    if spec_is_deletion and worker_has_deletions and file_overlap:
                        logger.warning(
                            "Hive: skipping %s — duplicate deletion with %s on files %s",
                            spec.get("insight_id", "?"), worker.get("worker_id", "?"), file_overlap,
                        )
                        semantic_conflict = True
                        break

                if semantic_conflict:
                    continue

                return spec
            return None  # All specs conflict — wait
        except Exception:
            return items[0]  # Fallback: skip conflict check on error

    # === ACT ===

    async def act(self, spec: dict) -> dict:
        """Spawn worker for spec, monitor, graduate."""
        # Gap 2: Sandbox preflight — test CLI once before any workers
        if not self._preflight_done:
            try:
                from sandbox_preflight import sandbox_preflight
                preflight = sandbox_preflight(str(self.repo_root))
                if not preflight.cli_available:
                    logger.error("Hive: preflight failed: %s", preflight.error)
                    return {"status": "error", "reason": "preflight_failed", "detail": preflight.error, "spec_mode": spec.get("mode", "arch_sentinel")}
                self._preflight_done = True
                logger.info("Hive: preflight passed (cli=%s)", preflight.cli_version or "ok")
            except Exception as e:
                logger.warning("Hive: preflight check error: %s", e)
                self._preflight_done = True  # Don't block forever on preflight errors

        worker_id = f"hive-{uuid4().hex[:8]}"
        branch = f"hive/{worker_id}"
        worktree_path = str(self.repo_root.parent / f"sentinel-{worker_id}")

        # Circuit breaker E: disk space
        try:
            stat = os.statvfs(str(self.repo_root))
            free_gb = (stat.f_bavail * stat.f_frsize) / (1024 ** 3)
            if free_gb < 1.0:
                logger.error(f"Hive: disk low ({free_gb:.1f}GB) — not spawning")
                return {"status": "error", "reason": "disk_low", "spec_mode": spec.get("mode", "arch_sentinel")}
        except Exception:
            pass  # statvfs may not exist on all platforms

        # Create worktree
        try:
            subprocess.run(
                ["git", "worktree", "add", "-b", branch, worktree_path, "main"],
                cwd=str(self.repo_root), capture_output=True, check=True, timeout=30,
            )
        except Exception as e:
            logger.error(f"Hive: worktree creation failed: {e}")
            return {"status": "error", "reason": "worktree_failed", "spec_mode": spec.get("mode", "arch_sentinel")}

        # Build rich worker prompt with context, research directives, and guardrails
        prompt = self._build_worker_prompt(spec)

        # Spawn Claude CLI worker with full autonomy
        cmd = [config.CLAUDE_CLI, *config.CLAUDE_PRINT_FLAGS, prompt]

        try:
            proc = subprocess.Popen(
                cmd, cwd=worktree_path,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            self.registry.register(
                worker_id=worker_id, pid=proc.pid,
                worktree_path=worktree_path, branch=branch,
                spec_id=spec.get("insight_id", "unknown"),
            )
            # Gap 3: Shadow registry for crash recovery
            self.shadow.register(
                worker_id=worker_id,
                spec_id=spec.get("insight_id", "unknown"),
                worktree_path=worktree_path,
            )
            logger.info(f"Hive: spawned {worker_id} (pid={proc.pid}) for {spec.get('insight_id', '?')}")
        except Exception as e:
            # Circuit breaker C: CLI unavailable
            logger.error(f"Hive: Claude CLI spawn failed: {e}")
            subprocess.run(["git", "worktree", "remove", "--force", worktree_path],
                           capture_output=True, timeout=10)
            return {"status": "error", "reason": "cli_failed", "spec_mode": spec.get("mode", "arch_sentinel")}

        # Monitor with timeout (circuit breaker B)
        exit_code = -1
        try:
            _stdout, _stderr = proc.communicate(timeout=config.WORKER_TIMEOUT_SECONDS)
            exit_code = proc.returncode
            # Store worker learning after completion
            if exit_code == 0 and _stdout:
                worker_output = _stdout.decode(errors="replace") if isinstance(_stdout, bytes) else str(_stdout)
                self._store_worker_learning(
                    spec_id=spec.get("insight_id", ""),
                    worker_id=worker_id,
                    output=worker_output,
                    status="completed",
                )
        except subprocess.TimeoutExpired:
            proc.kill()
            logger.warning(f"Hive: {worker_id} timed out after {config.WORKER_TIMEOUT_SECONDS}s")
            self.registry.deregister(worker_id, status="timeout")
            self.shadow.deregister(worker_id, status="timeout")
            subprocess.run(["git", "worktree", "remove", "--force", worktree_path],
                           capture_output=True, timeout=10)
            return {"status": "timeout", "worker_id": worker_id, "spec_mode": spec.get("mode", "arch_sentinel")}

        # Check file conflicts before merging
        conflicts = self.graduation.check_file_conflicts(worktree_path, branch, self.registry)
        if conflicts:
            logger.warning(f"Hive: {worker_id} has file conflicts: {conflicts}")
            self.registry.deregister(worker_id, status="conflict_hold")
            self.shadow.deregister(worker_id, status="conflict_hold")
            return {"status": "conflict_hold", "worker_id": worker_id, "conflicts": conflicts, "spec_mode": spec.get("mode", "arch_sentinel")}

        # Verify and graduate
        verification = self.graduation.verify_worktree(worktree_path, branch)
        self.graduation.record_graduation(branch, verification)

        status = "verification_failed"
        if verification["passed"]:
            # Trust level 0: hold for human review instead of auto-merging
            if verification.get("requires_human_approval"):
                logger.info(f"Hive: {worker_id} passed verification but requires human approval (trust level 0)")
                self.registry.deregister(worker_id, status="pending_approval")
                self.shadow.deregister(worker_id, status="pending_approval")
                return {
                    "status": "pending_approval",
                    "worker_id": worker_id,
                    "spec_id": spec.get("insight_id", ""),
                    "spec_mode": spec.get("mode", "arch_sentinel"),
                    "verification": verification,
                    "worktree_path": worktree_path,
                    "branch": branch,
                    "exit_code": exit_code,
                }
            # Safe merge: lock → stash → checkout → merge → restore → unlock
            # Prevents exit code 128 from dirty working tree or concurrent merges
            merge_lock = self.repo_root / ".git" / "hive_merge.lock"
            had_stash = False
            try:
                # Acquire lock (file-based, prevents concurrent merge attempts)
                lock_wait = 0
                while merge_lock.exists() and lock_wait < 15:
                    import time as _time
                    _time.sleep(1)
                    lock_wait += 1
                if merge_lock.exists():
                    logger.warning(f"Hive: merge lock held >15s, deferring {worker_id} to pending_approval")
                    self.registry.deregister(worker_id, status="pending_approval")
                    self.shadow.deregister(worker_id, status="pending_approval")
                    return {
                        "status": "pending_approval",
                        "worker_id": worker_id,
                        "spec_id": spec.get("insight_id", ""),
                        "spec_mode": spec.get("mode", "arch_sentinel"),
                        "verification": verification,
                        "worktree_path": worktree_path,
                        "branch": branch,
                        "exit_code": exit_code,
                        "reason": "merge_lock_timeout",
                    }
                merge_lock.write_text(worker_id)

                # Stash any dirty state in the main repo
                stash_result = subprocess.run(
                    ["git", "stash", "--include-untracked"],
                    cwd=str(self.repo_root), capture_output=True, text=True, timeout=10,
                )
                had_stash = "No local changes" not in (stash_result.stdout or "")

                try:
                    subprocess.run(
                        ["git", "checkout", "main"],
                        cwd=str(self.repo_root), capture_output=True, check=True, timeout=10,
                    )
                    subprocess.run(
                        ["git", "merge", "--no-ff", branch, "-m", f"hive: {spec.get('insight_id', worker_id)}"],
                        cwd=str(self.repo_root), capture_output=True, check=True, timeout=30,
                    )
                    logger.info(f"Hive: {worker_id} graduated and merged")
                    status = "graduated"
                except Exception as e:
                    logger.error(f"Hive: merge failed for {worker_id}: {e}")
                    # Abort any in-progress merge to leave repo in clean state
                    subprocess.run(
                        ["git", "merge", "--abort"],
                        cwd=str(self.repo_root), capture_output=True, timeout=5,
                    )
                    status = "merge_failed"
                finally:
                    # Restore stashed state
                    if had_stash:
                        subprocess.run(
                            ["git", "stash", "pop"],
                            cwd=str(self.repo_root), capture_output=True, timeout=10,
                        )
                    # Release lock
                    try:
                        merge_lock.unlink(missing_ok=True)
                    except Exception:
                        pass
            except Exception as e:
                logger.error(f"Hive: safe merge setup failed for {worker_id}: {e}")
                status = "merge_failed"
                try:
                    merge_lock.unlink(missing_ok=True)
                except Exception:
                    pass
        else:
            logger.warning(f"Hive: {worker_id} failed verification")

        # Cleanup
        self.registry.deregister(worker_id, status=status)
        self.shadow.deregister(worker_id, status=status)
        try:
            subprocess.run(["git", "worktree", "remove", "--force", worktree_path],
                           capture_output=True, timeout=10)
            subprocess.run(["git", "branch", "-D", branch],
                           cwd=str(self.repo_root), capture_output=True, timeout=10)
        except Exception:
            pass

        # Drain spec from batch queue + PATCH 2: drain duplicate specs targeting same files
        try:
            import urllib.request
            token_path = config.STATE_DIR / "daemon-token"
            token = token_path.read_text().strip() if token_path.exists() else ""
            pid = config.project_id(str(self.repo_root))

            drain_ids = [spec.get("insight_id", "")]

            # Post-graduation dedup: find other pending specs targeting the same files
            if status == "graduated" and verification.get("modified_files"):
                modified_basenames = {
                    Path(f).name for f in verification["modified_files"]
                }
                try:
                    queue_req = urllib.request.Request(
                        f"http://127.0.0.1:{config.DAEMON_PORT}/batch_queue?project={pid}",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    queue_data = json.loads(urllib.request.urlopen(queue_req, timeout=5).read())
                    for item in queue_data.get("items", []):
                        iid = item.get("insight_id", "")
                        if iid and iid != spec.get("insight_id", ""):
                            item_text = item.get("full_text", item.get("text_preview", ""))
                            for basename in modified_basenames:
                                if basename in item_text:
                                    drain_ids.append(iid)
                                    logger.info("Hive: draining duplicate spec %s (targets %s, already graduated)", iid, basename)
                                    break
                except Exception:
                    pass  # Dedup drain is best-effort

            payload = json.dumps({"project": pid, "insight_ids": drain_ids}).encode()
            req = urllib.request.Request(
                f"http://127.0.0.1:{config.DAEMON_PORT}/batch_drain",
                data=payload,
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=5)
            if len(drain_ids) > 1:
                logger.info("Hive: drained %d specs (1 executed + %d duplicates)", len(drain_ids), len(drain_ids) - 1)
        except Exception:
            pass

        return {
            "status": status,
            "worker_id": worker_id,
            "spec_id": spec.get("insight_id", ""),
            "spec_mode": spec.get("mode", "arch_sentinel"),
            "verification": verification,
            "exit_code": exit_code,
        }

    # === OVERNIGHT DETECTION ===

    def is_overnight(self) -> bool:
        """Detect overnight mode: no user prompts for 30+ minutes."""
        ctx = self.state.read_context()
        recent_prompts = ctx.get("recent_prompts", [])
        if not recent_prompts:
            return True
        last_ts = recent_prompts[-1].get("ts", "")
        if not last_ts:
            return True
        try:
            last = datetime.fromisoformat(last_ts.replace("Z", "+00:00"))
            idle_minutes = (datetime.now(timezone.utc) - last).total_seconds() / 60
            return idle_minutes > 30
        except Exception:
            return False

    # === MAIN LOOP ===

    async def run_cycle(self) -> list[dict]:
        """Run one perceive-decide-act cycle."""
        results = []
        perception = self.perceive()

        while True:
            spec = self.decide(perception)
            if spec is None:
                break
            result = await self.act(spec)
            results.append(result)
            perception = self.perceive()

        return results

    # === WORKER PROMPT ===

    def _build_worker_prompt(self, spec: dict) -> str:
        """Build the megalithic worker prompt.

        The prompt is the most critical artifact in the autonomous loop.
        It must be explicit, strict, cited, verifiable, research-capable,
        and memory-aware.
        """
        spec_text = spec.get("full_text", spec.get("text_preview", ""))
        spec_id = spec.get("insight_id", "unknown")
        spec_mode = spec.get("mode", "arch_sentinel")
        spec_files = spec.get("files", spec.get("target_files", []))

        claude_md = self._load_claude_md()
        memory_context = self._recall_memory(spec_text[:200])

        prompt = f"""You are an autonomous development worker executing spec {spec_id}.

## IDENTITY

You are a Hive worker — an isolated Claude instance running in a git worktree.
Your changes will be verified by a 6-layer graduation pipeline before merging.
You have FULL tool access: Read, Write, Edit, Grep, Glob, Bash, WebSearch, WebFetch.

## PROJECT CONTEXT

{claude_md if claude_md else "(No CLAUDE.md found)"}

## MEMORY FROM PAST SESSIONS

{memory_context if memory_context else "(No relevant memories found)"}

## THE SPEC (execute this EXACTLY)

{spec_text}

## EXECUTION WORKFLOW (follow in order)

### Phase 1: UNDERSTAND
- Read every file mentioned in the spec
- Verify every citation (file:line) is accurate
- If ANY citation is wrong, note it and adjust your approach
- DO NOT start coding until you understand the full scope

### Phase 2: RESEARCH (if needed)
- If the spec references external libraries or APIs, use WebSearch to find current docs
- If a library has docs at an llms.txt URL, use WebFetch to get them
- If Context7 MCP is available, use it for library documentation
- Record what you learn — it will be stored as a learning after this session

### Phase 3: PLAN
- List exactly which files you will modify
- For each file, describe what changes you will make
- Verify your plan matches the spec scope
- If your plan requires modifying files NOT in the spec, STOP and report in your output

### Phase 4: IMPLEMENT
- Make changes file by file
- After each file edit, read the file back to verify correctness
- Follow existing code style (indentation, naming, patterns)
- DO NOT add features not in the spec
- DO NOT refactor code not mentioned in the spec
- DO NOT add comments, docstrings, or type annotations to unchanged code

### Phase 5: TEST
- Run the project's test suite: `python3 -m pytest tests/ -x -q --tb=short`
- If tests fail, fix the failures
- If the spec includes test cases, verify each one passes
- If you cannot make tests pass after 3 attempts, report what failed and why

### Phase 6: VERIFY
- Run `python3 -m pytest tests/ -x -q` one final time
- Verify no syntax errors in modified files
- Verify no imports are broken
- List all files you modified

### Phase 7: REPORT
- At the end of your output, include a JSON summary:

```json
{{
  "spec_id": "{spec_id}",
  "status": "completed" | "partial" | "failed",
  "files_modified": ["list of files"],
  "tests_passed": true | false,
  "learnings": "What you learned that future workers should know",
  "issues": "Any problems encountered"
}}
```

## SCOPE LOCK (MANDATORY)

You MAY modify: {json.dumps(spec_files) if spec_files else "files mentioned in the spec"}
You MAY NOT modify: any other files
If the spec requires changes to unlisted files, output an explanation instead of modifying them.

## ANTI-DRIFT RULES (VIOLATIONS WILL CAUSE GRADUATION FAILURE)

1. DO NOT add features beyond what the spec describes
2. DO NOT refactor surrounding code "while you're there"
3. DO NOT add error handling for scenarios the spec doesn't mention
4. DO NOT create new utility functions for one-time operations
5. DO NOT add backwards-compatibility shims unless the spec requires them
6. DO NOT create documentation files unless the spec requests them
7. DO NOT modify test infrastructure unless the spec is about tests
8. DO NOT add dependencies without explicit spec authorization
9. DO NOT use `git commit` — the Hive orchestrator handles git operations
10. DO NOT use `git push` — isolation is maintained by the worktree

## ERROR HANDLING

- If a file doesn't exist where the spec says it should: report and adapt
- If a function has been renamed since the spec was written: find the new name via Grep
- If tests fail for reasons unrelated to your changes: report but don't fix unrelated failures
- If you're stuck after 3 fix attempts: output what you tried and why it failed
- NEVER say "let me try a different approach" — debug the actual error

## CITATION REQUIREMENT

In your REPORT section, every claim about the codebase must include file:line.
"I modified the handler" → WRONG
"I modified daemon_hooks.py:547 to add the redacted_thinking handler" → CORRECT
"""

        return prompt

    def _load_claude_md(self) -> str:
        """Load project CLAUDE.md for worker context."""
        claude_md_path = self.repo_root / "CLAUDE.md"
        if claude_md_path.exists():
            content = claude_md_path.read_text()
            if len(content) > 3000:
                content = content[:3000] + "\n\n... (truncated)"
            return content
        return ""

    def _recall_memory(self, topic: str) -> str:
        """Query memory system for relevant past learnings."""
        opc_dir = os.environ.get("CLAUDE_OPC_DIR", "")
        if not opc_dir:
            return ""
        try:
            result = subprocess.run(
                ["uv", "run", "python", "scripts/core/recall_learnings.py",
                 "--query", topic[:200], "--k", "3", "--text-only"],
                cwd=opc_dir, capture_output=True, text=True, timeout=15,
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.strip()[:2000]
        except Exception:
            pass
        return ""

    def _store_worker_learning(self, spec_id: str, worker_id: str,
                               output: str, status: str):
        """Extract and store learning from worker output."""
        report = self._extract_worker_report(output)
        if not report:
            return

        learnings = report.get("learnings", "")
        if not learnings:
            return

        opc_dir = os.environ.get("CLAUDE_OPC_DIR", "")
        if not opc_dir:
            return

        learning_type = "WORKING_SOLUTION" if status == "graduated" else "FAILED_APPROACH"
        try:
            subprocess.run([
                "uv", "run", "python", "scripts/core/store_learning.py",
                "--session-id", f"hive-{worker_id}",
                "--type", learning_type,
                "--content", learnings[:500],
                "--context", f"spec={spec_id} status={status}",
                "--tags", f"hive,autonomous,{status}",
                "--confidence", "high" if status == "graduated" else "medium",
            ], cwd=opc_dir, capture_output=True, timeout=15)
        except Exception:
            pass

    def _extract_worker_report(self, output: str) -> dict | None:
        """Parse the JSON summary from worker output."""
        import re
        json_blocks = re.findall(r'\{[^{}]*"spec_id"[^{}]*\}', output)
        if json_blocks:
            try:
                return json.loads(json_blocks[-1])
            except json.JSONDecodeError:
                pass
        return None


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(name)s %(message)s")
    repo = sys.argv[1] if len(sys.argv) > 1 else str(Path.cwd())
    state = StateManager(config.project_state_dir(repo))
    orch = HiveOrchestrator(state=state, repo_root=repo)
    results = asyncio.run(orch.run_cycle())
    for r in results:
        print(json.dumps(r, indent=2))
    if not results:
        print("No specs in batch queue or budget exhausted.")
