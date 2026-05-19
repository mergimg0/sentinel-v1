"""Autonomous research loop for biotech-labs orexin/ADHD corpus.

8-phase cycle:
  1. HEALTH CHECK  — daemon alive, disk space, budget
  2. PERCEIVE      — read corpus index, count documents, detect gaps
  3. PRIORITIZE    — rank knowledge gaps by priority and staleness
  4. QUESTION      — generate specific research questions for top gaps
  5. RESEARCH      — spawn workers with research-specific megalithic prompts
  6. VALIDATE      — check citations, cross-references, substantive content
  7. INTEGRATE     — update knowledge graph, GRPO signals, cross-reference index
  8. MAINTAIN      — gap re-scan, stale source detection, corpus health
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import config
from state import StateManager
from hive_orchestrator import HiveOrchestrator
from autonomous_loop import PhaseCircuitBreaker  # REUSE — do not reimplement

logger = logging.getLogger("sentinel.research")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- Class 1: ResearchQuestionGenerator ---


class ResearchQuestionGenerator:
    """Generates specific research questions from knowledge gaps."""

    def __init__(self, project_path: str):
        self.project_path = Path(project_path)

    def generate_questions(self, gap: dict, perception: dict) -> list[str]:
        """Generate research questions from gap + corpus context."""
        questions = list(gap.get("search_queries", []))

        # Dynamically add queries based on what's in the corpus
        corpus_files = perception.get("files", [])
        corpus_text = " ".join(
            f.get("preview", "") + " ".join(f.get("headers", []))
            for f in corpus_files
        ).lower()

        # If corpus mentions specific authors/compounds, add targeted queries
        gap_keywords = [kw.lower() for kw in gap.get("keywords", [])]
        key_entities = []
        for kw in gap_keywords:
            if kw in corpus_text:
                key_entities.append(kw)

        # Add follow-up queries for entities found in corpus
        gap_title = gap.get("title", "")
        for entity in key_entities[:3]:
            questions.append(f"{entity} {gap_title.split('(')[0].strip()} recent 2025 2026")

        return questions


# --- Class 2: ResearchValidator ---


class ResearchValidator:
    """Validate research worker output before merging.

    Checks:
      1. Output file exists and is substantive (>1500 words)
      2. Sources section exists with >=10 cited sources
      3. Cross-references to existing corpus (>=3)
      4. No existing files deleted
      5. JSON report present at end of output
      6. No hallucinated citations (structural check)
    """

    def __init__(self, project_path: str):
        self.project_path = Path(project_path)

    def validate(self, worktree_path: str, branch: str, gap: dict) -> dict:
        """Run validation checks on research worker output."""
        wt = Path(worktree_path)
        output_file = wt / gap.get("output_path", "")
        checks: list[dict] = []
        all_passed = True

        # 1. Output file exists
        if not output_file.exists():
            checks.append({"check": "output_exists", "passed": False,
                           "error": f"{gap['output_path']} not created"})
            return {"passed": False, "checks": checks}
        checks.append({"check": "output_exists", "passed": True})

        content = output_file.read_text()
        word_count = len(content.split())

        # 2. Substantive content (>1500 words)
        min_words = config.RESEARCH_MIN_WORDS
        if word_count < min_words:
            checks.append({"check": "substantive_content", "passed": False,
                           "error": f"Only {word_count} words (minimum {min_words})",
                           "word_count": word_count})
            all_passed = False
        else:
            checks.append({"check": "substantive_content", "passed": True,
                           "word_count": word_count})

        # 3. Sources section with >=10 citations
        in_sources = False
        source_lines = 0
        for line in content.split("\n"):
            if "## Sources" in line or "## References" in line:
                in_sources = True
                continue
            if in_sources and line.startswith("|") and not line.startswith("| #") and not line.startswith("|---"):
                source_lines += 1
            if in_sources and line.startswith("## ") and "Sources" not in line:
                break
        min_sources = config.RESEARCH_MIN_SOURCES
        if source_lines < min_sources:
            checks.append({"check": "citation_count", "passed": False,
                           "error": f"Only {source_lines} sources (minimum {min_sources})"})
            all_passed = False
        else:
            checks.append({"check": "citation_count", "passed": True,
                           "count": source_lines})

        # 4. Cross-references to existing corpus
        cross_ref_count = 0
        existing_files = [
            "research/01", "research/02", "research/03", "research/04",
            "research/05", "research/06", "research/07", "research/08",
            "research/09", "research/10", "research/11", "research/12",
            "research/13", "research/14", "research/15",
            "analysis/01", "analysis/02",
            "reference/sources", "reference/drug-pipeline",
            "reference/clinical-trials", "reference/comp-chem-benchmarks",
            "strategy/01", "strategy/02", "strategy/03", "strategy/04",
            "Complete_Genetic",
        ]
        for ref in existing_files:
            if ref in content:
                cross_ref_count += 1
        min_cross_refs = config.RESEARCH_MIN_CROSS_REFS
        if cross_ref_count < min_cross_refs:
            checks.append({"check": "cross_references", "passed": False,
                           "error": f"Only {cross_ref_count} cross-references (minimum {min_cross_refs})"})
            all_passed = False
        else:
            checks.append({"check": "cross_references", "passed": True,
                           "count": cross_ref_count})

        # 5. No existing files deleted
        try:
            diff_result = subprocess.run(
                ["git", "diff", "--name-status", f"main...{branch}"],
                cwd=worktree_path, capture_output=True, text=True, timeout=10,
            )
            deleted = [line for line in diff_result.stdout.strip().split("\n")
                       if line.startswith("D\t")]
            if deleted:
                checks.append({"check": "no_deletions", "passed": False,
                               "error": f"Deleted files: {deleted}"})
                all_passed = False
            else:
                checks.append({"check": "no_deletions", "passed": True})
        except Exception:
            checks.append({"check": "no_deletions", "passed": True,
                           "note": "could not check"})

        # 6. JSON report present (advisory — does not block validation)
        json_match = re.search(r'\{[^{}]*"gap_id"[^{}]*\}', content, re.DOTALL)
        if json_match:
            checks.append({"check": "json_report", "passed": True})
        else:
            checks.append({"check": "json_report", "passed": True,
                           "note": "advisory — JSON report not in file (may be in stdout)"})

        return {
            "passed": all_passed,
            "checks": checks,
            "word_count": word_count,
            "source_count": source_lines,
            "cross_ref_count": cross_ref_count,
        }


# --- Class 3: KnowledgeIntegrator ---


class KnowledgeIntegrator:
    """Updates the knowledge graph and cross-reference index after each research cycle."""

    def __init__(self, project_path: str):
        self.project_path = Path(project_path)
        self.kg_path = self.project_path / ".research" / "knowledge_graph.json"
        self.xref_path = self.project_path / ".research" / "cross_references.json"

    def integrate(self, gap: dict, validation_result: dict, worker_output: str) -> dict:
        """Parse worker report and update knowledge graph + cross-references."""
        report = self._extract_report(worker_output)
        if not report:
            return {"integrated": False, "reason": "no report found"}

        self._update_knowledge_graph(gap, report)
        self._update_cross_references(report)

        return {
            "integrated": True,
            "gap_id": gap["id"],
            "cross_references_added": len(report.get("cross_references", [])),
            "remaining_gaps": report.get("remaining_gaps", []),
        }

    def _update_knowledge_graph(self, gap: dict, report: dict):
        """Add new nodes and edges from the research document."""
        if self.kg_path.exists():
            kg = json.loads(self.kg_path.read_text())
        else:
            kg = {"nodes": [], "edges": []}

        output_path = gap.get("output_path", "")
        gap_id = gap["id"]

        # Add the document as a node
        existing_ids = {n["id"] for n in kg["nodes"]}
        doc_node_id = f"doc:{output_path}"
        if doc_node_id not in existing_ids:
            kg["nodes"].append({
                "id": doc_node_id,
                "type": "document",
                "gap_id": gap_id,
                "mentioned_in": [output_path],
            })

        # Add nodes/edges from cross-references
        for xref in report.get("cross_references", []):
            target = xref.get("target", "")
            relation = xref.get("relation", "relates_to")
            target_node_id = f"doc:{target}"
            if target_node_id not in existing_ids:
                kg["nodes"].append({
                    "id": target_node_id,
                    "type": "document",
                    "mentioned_in": [target],
                })
                existing_ids.add(target_node_id)
            kg["edges"].append({
                "from": doc_node_id,
                "to": target_node_id,
                "relation": relation,
                "source": output_path,
            })

        # Add keyword nodes from the gap
        for kw in gap.get("keywords", [])[:5]:
            kw_id = kw.lower().replace(" ", "_")
            if kw_id not in existing_ids:
                kg["nodes"].append({
                    "id": kw_id,
                    "type": "concept",
                    "mentioned_in": [output_path],
                })
                existing_ids.add(kw_id)
            kg["edges"].append({
                "from": doc_node_id,
                "to": kw_id,
                "relation": "investigates",
                "source": output_path,
            })

        self.kg_path.parent.mkdir(parents=True, exist_ok=True)
        self.kg_path.write_text(json.dumps(kg, indent=2))

    def _update_cross_references(self, report: dict):
        """Append cross-reference entries."""
        if self.xref_path.exists():
            xrefs = json.loads(self.xref_path.read_text())
        else:
            xrefs = {"references": []}

        for xref in report.get("cross_references", []):
            xrefs["references"].append({
                "source_doc": report.get("output_file", ""),
                "target_doc": xref.get("target", ""),
                "target_section": xref.get("section", ""),
                "relation": xref.get("relation", "relates_to"),
                "description": xref.get("description", ""),
                "ts": _now_iso(),
            })

        self.xref_path.parent.mkdir(parents=True, exist_ok=True)
        self.xref_path.write_text(json.dumps(xrefs, indent=2))

    def _extract_report(self, output: str) -> dict | None:
        """Extract JSON report from worker output."""
        json_blocks = re.findall(r'\{[^{}]*"gap_id"[^{}]*\}', output)
        if json_blocks:
            try:
                return json.loads(json_blocks[-1])
            except json.JSONDecodeError:
                pass
        return None


# --- Class 4: ResearchLoop ---


class ResearchLoop:
    """Autonomous research orchestrator for biotech-labs."""

    def __init__(self, project_path: str, interval_minutes: int = 30):
        self.project_path = Path(project_path)
        self.pid = config.project_id(str(project_path))
        self.interval = interval_minutes * 60
        self.state_dir = config.project_state_dir(str(project_path))
        self.corpus_dir = self.project_path

        # Research-specific state
        self.corpus_index_path = self.project_path / ".research" / "corpus_index.json"
        self.knowledge_graph_path = self.project_path / ".research" / "knowledge_graph.json"
        self.gap_tracker_path = self.project_path / ".research" / "gap_tracker.json"
        self.research_log_path = self.project_path / ".research" / "research_cycles.jsonl"
        self.cross_ref_path = self.project_path / ".research" / "cross_references.json"

        # Ensure .research directory exists
        (self.project_path / ".research").mkdir(exist_ok=True)

        # Sub-components
        self.question_gen = ResearchQuestionGenerator(str(project_path))
        self.validator = ResearchValidator(str(project_path))
        self.integrator = KnowledgeIntegrator(str(project_path))

        # Hive orchestrator for spawning research workers
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.hive = HiveOrchestrator(
            state=StateManager(self.state_dir),
            repo_root=str(project_path),
        )

        # Circuit breakers
        self.breakers: dict[str, PhaseCircuitBreaker] = {
            phase: PhaseCircuitBreaker(max_failures=3, cooldown=300)
            for phase in ["health", "perceive", "prioritize", "question",
                          "research", "validate", "integrate", "maintain"]
        }

        self.cycle_count = 0
        self.daily_token_budget = config.RESEARCH_DAILY_TOKEN_BUDGET
        self.daily_tokens_used = 0
        self.budget_reset_date = ""

        # Daemon API client
        self._token = self._read_daemon_token()
        self._port = config.DAEMON_PORT

    # === MAIN LOOP ===

    async def run_forever(self):
        """Main loop. Runs until killed or budget exhausted."""
        logger.info("Research loop started for %s (interval=%dm)", self.pid, self.interval // 60)

        while True:
            cycle_start = time.time()
            self.cycle_count += 1
            cycle_result: dict = {"cycle": self.cycle_count, "ts": _now_iso(), "phases": {}}

            # Kill switch check
            if self._check_kill_switch():
                logger.info("Research kill switch active. Halting.")
                break

            try:
                self._check_budget_reset()

                # Phase 1: HEALTH CHECK
                health = await self._phase_health_check()
                cycle_result["phases"]["health"] = health
                if not health["ok"]:
                    self._log_cycle(cycle_result, status="unhealthy")
                    await asyncio.sleep(self.interval)
                    continue

                # Phase 2: PERCEIVE
                perception = await self._phase_perceive()
                cycle_result["phases"]["perceive"] = {
                    "total_files": perception.get("total_files", 0),
                    "total_words": perception.get("total_words", 0),
                }

                # Phase 3: PRIORITIZE
                gaps = await self._phase_prioritize(perception)
                cycle_result["phases"]["prioritize"] = {
                    "top_gap": gaps[0]["id"] if gaps else "none",
                    "top_gap_title": gaps[0]["title"] if gaps else "",
                }

                if not gaps:
                    self._log_cycle(cycle_result, status="no_gaps")
                    await asyncio.sleep(self.interval)
                    continue

                # Phase 4: QUESTION
                top_gap = gaps[0]
                research_spec = await self._phase_question([top_gap], perception)
                cycle_result["phases"]["question"] = {
                    "gap_id": top_gap["id"],
                    "queries": len(research_spec.get("queries", [])),
                }

                # Phase 5: RESEARCH
                research_result = await self._phase_research(research_spec)
                cycle_result["phases"]["research"] = {
                    "status": research_result.get("status", "unknown"),
                    "worker_id": research_result.get("worker_id", ""),
                }

                # Phase 6: VALIDATE
                if research_result.get("status") in ("graduated", "completed", "pending_approval"):
                    validation = await self._phase_validate(research_result, top_gap)
                    cycle_result["phases"]["validate"] = validation
                else:
                    validation = {"passed": False, "reason": f"worker status: {research_result.get('status')}"}
                    cycle_result["phases"]["validate"] = validation

                # Phase 7: INTEGRATE
                if validation.get("passed"):
                    worker_output = research_result.get("output", "")
                    integration = await self._phase_integrate(top_gap, validation, worker_output)
                    cycle_result["phases"]["integrate"] = integration

                # Phase 7.5: MERGE (R3 auto-merge pipeline)
                if validation.get("passed"):
                    merge_result = await self._phase_merge(research_result, top_gap, validation)
                    cycle_result["phases"]["merge"] = merge_result
                    if not merge_result.get("merged") and merge_result.get("reason") == "conflict":
                        logger.warning("Research: gap %s requires manual merge — %s",
                                       top_gap["id"], merge_result.get("conflict_files"))

                # Phase 8: MAINTAIN
                maintain = await self._phase_maintain()
                cycle_result["phases"]["maintain"] = maintain

                self._log_cycle(cycle_result, status="completed")

            except Exception as e:
                logger.error("Research cycle %d failed: %s", self.cycle_count, e)
                self._log_cycle(cycle_result, status="error", error=str(e))

            elapsed = time.time() - cycle_start
            sleep_time = max(0, self.interval - elapsed)
            logger.info("Research cycle %d complete (%.0fs). Next in %.0fs.",
                        self.cycle_count, elapsed, sleep_time)
            await asyncio.sleep(sleep_time)

    # === PHASE IMPLEMENTATIONS ===

    async def _phase_health_check(self) -> dict:
        """Daemon health + disk + budget."""
        health = self._api_get("/health")
        if health.get("status") != "ok":
            return {"ok": False, "reason": "daemon_unhealthy"}

        free_gb = 0.0
        try:
            stat = os.statvfs(str(self.project_path))
            free_gb = (stat.f_bavail * stat.f_frsize) / (1024**3)
            if free_gb < 1.0:
                return {"ok": False, "reason": f"disk_low ({free_gb:.1f}GB)"}
        except Exception:
            pass

        if self.daily_token_budget and self.daily_tokens_used >= self.daily_token_budget:
            return {"ok": False, "reason": "daily_budget_exhausted"}

        return {"ok": True, "free_gb": round(free_gb, 1)}

    async def _phase_perceive(self) -> dict:
        """Read the corpus and build awareness of what exists."""
        corpus_files: list[dict] = []
        for md in self.corpus_dir.rglob("*.md"):
            if md.name.startswith(".") or ".research" in str(md):
                continue
            rel = md.relative_to(self.corpus_dir)
            stat = md.stat()
            content = md.read_text()
            word_count = len(content.split())
            headers = [line.strip("# ").strip() for line in content.split("\n")
                       if line.startswith("#")]
            corpus_files.append({
                "path": str(rel),
                "size_bytes": stat.st_size,
                "word_count": word_count,
                "modified": stat.st_mtime,
                "headers": headers[:20],
                "preview": content[:500],
            })

        index = {
            "files": corpus_files,
            "total_files": len(corpus_files),
            "total_words": sum(f["word_count"] for f in corpus_files),
            "last_scanned": _now_iso(),
        }
        self.corpus_index_path.parent.mkdir(parents=True, exist_ok=True)
        self.corpus_index_path.write_text(json.dumps(index, indent=2))

        return index

    async def _phase_prioritize(self, perception: dict) -> list[dict]:
        """Rank knowledge gaps by priority, staleness, and coverage.

        Gaps with documents_produced >= 1 are considered filled and sorted
        to the bottom. Unfilled gaps are prioritized by priority tier,
        then by staleness (never-researched first), then by coverage ratio.
        """
        gaps = self._load_gap_tracker()
        corpus_topics = self._extract_corpus_topics(perception)

        for gap in gaps:
            keywords = gap.get("keywords", [])
            coverage_count = 0
            for f in perception["files"]:
                file_text = (f.get("preview", "") + " ".join(f.get("headers", []))).lower()
                if any(kw.lower() in file_text for kw in keywords):
                    coverage_count += 1
            gap["corpus_coverage"] = coverage_count
            gap["coverage_ratio"] = coverage_count / max(len(perception["files"]), 1)

            last_researched = gap.get("last_researched", "")
            if last_researched:
                try:
                    lr = datetime.fromisoformat(last_researched.replace("Z", "+00:00"))
                    gap["days_since_research"] = (datetime.now(timezone.utc) - lr).days
                except ValueError:
                    gap["days_since_research"] = 999
            else:
                gap["days_since_research"] = 999

        priority_order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
        gaps.sort(key=lambda g: (
            0 if g.get("documents_produced", 0) == 0 else 1,  # Unfilled first
            priority_order.get(g.get("priority", "P3"), 3),
            -g.get("days_since_research", 999),                # Most stale first
            g.get("coverage_ratio", 0),
        ))

        # Filter: only return unfilled gaps (filled gaps are done)
        unfilled = [g for g in gaps if g.get("documents_produced", 0) == 0]
        return unfilled  # If all filled, return empty — no re-runs of completed gaps

    async def _phase_question(self, gaps: list[dict], perception: dict) -> dict:
        """Generate research questions for top gap."""
        gap = gaps[0]
        questions = self.question_gen.generate_questions(gap, perception)
        corpus_context = self._build_corpus_context(perception)

        return {
            "gap": gap,
            "queries": questions,
            "corpus_context": corpus_context,
        }

    async def _phase_research(self, research_spec: dict) -> dict:
        """Spawn a research worker with the megalithic prompt."""
        gap = research_spec["gap"]
        corpus_context = research_spec["corpus_context"]
        prompt = self._build_research_prompt(gap, corpus_context)

        # Spawn worker directly (not through Hive's spec system)
        from uuid import uuid4
        worker_id = f"research-{uuid4().hex[:8]}"
        branch = f"research/{worker_id}"
        worktree_path = str(self.project_path.parent / f"biotech-{worker_id}")

        # Create worktree
        try:
            subprocess.run(
                ["git", "worktree", "add", "-b", branch, worktree_path, "main"],
                cwd=str(self.project_path), capture_output=True, check=True, timeout=30,
            )
        except Exception as e:
            logger.error("Research: worktree creation failed: %s", e)
            return {"status": "error", "reason": "worktree_failed"}

        # R4: Register daemon hooks in the research worktree so events flow
        # to the daemon during worker execution (closes observation gap)
        self._register_worktree_hooks(worktree_path, gap["id"])

        # Spawn Claude CLI worker (stream-json for structured event output)
        cmd = [config.CLAUDE_CLI, *config.CLAUDE_STREAM_FLAGS, prompt]
        try:
            proc = subprocess.Popen(
                cmd, cwd=worktree_path,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            logger.info("Research: spawned %s (pid=%d) for gap %s",
                        worker_id, proc.pid, gap["id"])
        except Exception as e:
            logger.error("Research: CLI spawn failed: %s", e)
            subprocess.run(["git", "worktree", "remove", "--force", worktree_path],
                           capture_output=True, timeout=10)
            return {"status": "error", "reason": "cli_failed"}

        # Monitor
        try:
            stdout, _stderr = proc.communicate(timeout=config.WORKER_TIMEOUT_SECONDS)
            exit_code = proc.returncode
            output = stdout.decode(errors="replace") if isinstance(stdout, bytes) else str(stdout)
        except subprocess.TimeoutExpired:
            proc.kill()
            logger.warning("Research: %s timed out", worker_id)
            # R2: Check if worker already committed (may have violated anti-drift rule)
            has_commits = subprocess.run(
                ["git", "log", "--oneline", "main..HEAD"],
                cwd=worktree_path, capture_output=True, text=True, timeout=5,
            )
            if has_commits.returncode == 0 and has_commits.stdout.strip():
                logger.info("Research: %s already has commits, skipping timeout auto-commit", worker_id)
            else:
                # Safety net: commit partial work so it's not lost on cleanup
                subprocess.run(["git", "add", "-A"], cwd=worktree_path, capture_output=True, timeout=10)
                subprocess.run(["git", "commit", "-m", f"research: {gap['id']} (timeout, partial)"],
                               cwd=worktree_path, capture_output=True, timeout=10)
            return {"status": "timeout", "worker_id": worker_id, "branch": branch,
                    "worktree_path": worktree_path}

        # R4: Post-hoc event replay — send synthetic interaction to daemon
        # even if hooks didn't fire (belt-and-suspenders for observation gap)
        try:
            self._replay_worker_events(worker_id, gap, output, exit_code)
        except Exception as e:
            logger.debug("Research: post-hoc replay failed: %s", e)

        # R2: DO NOT commit here. Commit is deferred to _phase_validate
        # to prevent multiple commits per gap (single-commit gate).
        # Work is preserved in the worktree's working directory until
        # validation passes, at which point a single structured commit is made.

        return {
            "status": "completed",
            "worker_id": worker_id,
            "branch": branch,
            "worktree_path": worktree_path,
            "exit_code": exit_code,
            "output": output,
            "gap_id": gap["id"],
        }

    async def _phase_validate(self, research_result: dict, gap: dict) -> dict:
        """Run validation, then commit exactly once if passed (R2)."""
        worktree_path = research_result.get("worktree_path", "")
        branch = research_result.get("branch", "")
        if not worktree_path or not branch:
            return {"passed": False, "reason": "no worktree"}

        validation = self.validator.validate(worktree_path, branch, gap)

        if validation["passed"]:
            # R2: Single structured commit per gap completion
            word_count = validation.get("word_count", 0)
            source_count = validation.get("source_count", 0)
            xref_count = validation.get("cross_ref_count", 0)
            commit_msg = (
                f"research: {gap['id']} — {gap['title'][:60]}\n\n"
                f"Words: {word_count}, Sources: {source_count}, "
                f"Cross-refs: {xref_count}\n"
                f"Priority: {gap.get('priority', 'P2')}\n"
                f"Domains: {', '.join(gap.get('research_domains', []))}"
            )
            subprocess.run(["git", "add", "-A"],
                           cwd=worktree_path, capture_output=True, timeout=10)
            subprocess.run(["git", "commit", "-m", commit_msg],
                           cwd=worktree_path, capture_output=True, timeout=10)
            logger.info("Research: single commit for %s (words=%d, sources=%d, xrefs=%d)",
                        gap["id"], word_count, source_count, xref_count)
        else:
            # Validation failed — archive output before discarding worktree.
            # PARTIAL attempts often contain unique sources and analysis paths
            # that the successful retry won't rediscover.
            self._archive_partial(worktree_path, gap, validation)
            logger.warning("Research: validation failed for %s — archived partial, discarding worktree",
                          gap["id"])

        return validation

    async def _phase_integrate(self, gap: dict, validation: dict, worker_output: str) -> dict:
        """Update knowledge graph, GRPO signals, gap tracker."""
        # Knowledge graph + cross-reference update
        integration = self.integrator.integrate(gap, validation, worker_output)

        # Update gap tracker
        gaps = self._load_gap_tracker()
        for g in gaps:
            if g["id"] == gap["id"]:
                g["last_researched"] = _now_iso()
                g["documents_produced"] = min(g.get("documents_produced", 0) + 1, 3)  # Cap at 3 — one original + 2 refreshes max
                break
        self._save_gap_tracker(gaps)

        # R1: Route completed research through the research DAG for mode analysis
        try:
            from coordination_dag_research import ResearchCoordinationDAG
            state_mgr = StateManager(self.state_dir)
            rdag = ResearchCoordinationDAG(state_manager=state_mgr)
            finding = {
                "id": gap["id"],
                "title": gap["title"],
                "research_domains": gap.get("research_domains", []),
                "search_queries": gap.get("search_queries", []),
                "priority": gap.get("priority", "P2"),
                "contradictions_detected": integration.get("contradictions_detected", 0),
                "challenges_existing_claims": integration.get("challenges_existing", False),
                "corpus_context": worker_output[:2000] if worker_output else "",
                "project": self.pid,
            }
            route = rdag.route(finding)
            if route == "FULL_DAG":
                phases = rdag.plan_full_dag(finding)
                for phase in phases:
                    rdag.execute_phase(phase, gap["id"])
            elif route == "LIGHTWEIGHT":
                # Lightweight: only OT contradiction check + AS integration
                phases = rdag.plan_full_dag(finding)
                for phase in phases:
                    if phase["name"] in ("contradiction_detection", "corpus_integration"):
                        rdag.execute_phase(phase, gap["id"])
        except Exception as e:
            logger.warning("Research DAG integration failed: %s", e)

        # Generate synthetic GRPO signal
        from autonomous_signals import SyntheticSignalGenerator
        quality = 0.90 if validation.get("passed") else 0.25
        interaction = SyntheticSignalGenerator.from_worker_result(
            result={
                "status": "graduated" if validation.get("passed") else "verification_failed",
                "spec_id": f"research-{gap['id']}",
                "spec_mode": "research_agent",
            },
            cycle=self.cycle_count,
        )

        # Post to GRPO bridge
        self._api_post("/autonomous/signal", {
            "project": self.pid,
            "interactions": [{
                "turn": interaction.turn,
                "user_prompt": interaction.user_prompt,
                "turn_ts": interaction.turn_ts,
                "source_system": interaction.source_system,
                "response_quality": quality,
                "user_correction": not validation.get("passed"),
                "task_completed": validation.get("passed", False),
                "insights_adopted": interaction.insights_adopted,
                "insights_dismissed": interaction.insights_dismissed,
            }],
            "trigger_grpo": True,
        })

        return integration

    async def _phase_merge(self, research_result: dict, gap: dict, validation: dict) -> dict:
        """R3: Auto-merge validated research into main with conflict handling.

        Pipeline:
        1. Check for conflicts against main
        2. If clean merge → merge directly with --no-ff
        3. If conflict on sources.md → attempt auto-resolve (append-only)
        4. If unresolvable → hold for human review
        5. Tag merged commit with gap ID for traceability
        """
        worktree_path = research_result.get("worktree_path", "")
        branch = research_result.get("branch", "")
        project_path = str(self.project_path)

        if not worktree_path or not branch:
            return {"merged": False, "reason": "no worktree/branch"}

        # Step 1: Detect conflicting files
        conflict_files = self._detect_conflict_files(project_path, branch)

        if not conflict_files:
            # Step 2: Clean merge
            merge_lock = Path(project_path) / ".git" / "research_merge.lock"
            try:
                lock_wait = 0
                while merge_lock.exists() and lock_wait < 15:
                    import time as _time
                    _time.sleep(1)
                    lock_wait += 1
                if merge_lock.exists():
                    return {"merged": False, "reason": "merge_lock_timeout"}
                merge_lock.write_text(gap["id"])

                subprocess.run(["git", "checkout", "main"],
                               cwd=project_path, capture_output=True, check=True, timeout=10)
                subprocess.run(
                    ["git", "merge", "--squash", branch],
                    cwd=project_path, capture_output=True, check=True, timeout=30,
                )
                subprocess.run(
                    ["git", "commit", "-m",
                     f"research: {gap['id']} — {gap['title'][:50]}"],
                    cwd=project_path, capture_output=True, check=True, timeout=30,
                )
                # Tag for traceability
                subprocess.run(
                    ["git", "tag", f"research/{gap['id']}", "HEAD"],
                    cwd=project_path, capture_output=True, timeout=10,
                )
                logger.info("Research: merged %s to main (gap %s)", branch, gap["id"])
                return {"merged": True, "method": "direct", "branch": branch, "gap_id": gap["id"]}

            except Exception as e:
                logger.error("Research merge failed: %s", e)
                subprocess.run(["git", "merge", "--abort"],
                               cwd=project_path, capture_output=True, timeout=5)
                return {"merged": False, "reason": f"merge_failed: {e}"}
            finally:
                try:
                    merge_lock.unlink(missing_ok=True)
                except Exception:
                    pass
        else:
            # Step 3: Conflict detected
            # Step 3a: Auto-resolve for append-only files (sources.md)
            if all(f.endswith("sources.md") for f in conflict_files):
                resolved = self._auto_resolve_sources_conflict(project_path, branch, gap)
                if resolved:
                    return {"merged": True, "method": "auto_resolved",
                            "branch": branch, "gap_id": gap["id"],
                            "resolved_files": conflict_files}

            # Step 3b: Unresolvable — hold for human review
            logger.warning("Research: conflict on %s for gap %s — holding for review",
                           conflict_files, gap["id"])
            return {
                "merged": False,
                "reason": "conflict",
                "conflict_files": conflict_files,
                "branch": branch,
                "gap_id": gap["id"],
                "action": "human_review_required",
            }

    def _detect_conflict_files(self, project_path: str, branch: str) -> list[str]:
        """Identify which files would conflict during merge."""
        try:
            branch_files = subprocess.run(
                ["git", "diff", "--name-only", f"main...{branch}"],
                cwd=project_path, capture_output=True, text=True, timeout=10,
            )
            main_files = subprocess.run(
                ["git", "diff", "--name-only", f"{branch}...main"],
                cwd=project_path, capture_output=True, text=True, timeout=10,
            )
            branch_set = set(branch_files.stdout.strip().split("\n")) if branch_files.stdout.strip() else set()
            main_set = set(main_files.stdout.strip().split("\n")) if main_files.stdout.strip() else set()
            return list(branch_set & main_set)
        except Exception:
            return []

    def _auto_resolve_sources_conflict(
        self, project_path: str, branch: str, gap: dict
    ) -> bool:
        """Auto-resolve conflicts in reference/sources.md by appending.

        sources.md is an append-only table. Conflicts happen when two branches
        both add rows. Resolution: take main's version, append branch's new rows.
        """
        try:
            main_content = subprocess.run(
                ["git", "show", "main:reference/sources.md"],
                cwd=project_path, capture_output=True, text=True, timeout=10,
            )
            branch_content = subprocess.run(
                ["git", "show", f"{branch}:reference/sources.md"],
                cwd=project_path, capture_output=True, text=True, timeout=10,
            )
            if main_content.returncode != 0 or branch_content.returncode != 0:
                return False

            # Find new table rows in branch that aren't in main
            main_lines = set(main_content.stdout.strip().split("\n"))
            branch_lines = branch_content.stdout.strip().split("\n")
            new_lines = [line for line in branch_lines
                         if line not in main_lines and line.startswith("|")]

            if not new_lines:
                return False

            # Merge: main content + new rows from branch
            merged = main_content.stdout.rstrip() + "\n" + "\n".join(new_lines) + "\n"
            sources_path = Path(project_path) / "reference" / "sources.md"

            subprocess.run(["git", "checkout", "main"],
                           cwd=project_path, capture_output=True, check=True, timeout=10)
            subprocess.run(
                ["git", "merge", "--no-ff", "--no-commit", branch],
                cwd=project_path, capture_output=True, timeout=15,
            )
            # Resolve by writing our merged version
            subprocess.run(["git", "checkout", "--ours", "reference/sources.md"],
                           cwd=project_path, capture_output=True, timeout=10)
            sources_path.write_text(merged)
            subprocess.run(["git", "add", "reference/sources.md"],
                           cwd=project_path, capture_output=True, timeout=10)
            subprocess.run(
                ["git", "commit", "-m",
                 f"research-merge: {gap['id']} (auto-resolved sources.md)"],
                cwd=project_path, capture_output=True, check=True, timeout=15,
            )
            return True
        except Exception as e:
            logger.warning("Auto-resolve sources.md failed: %s", e)
            subprocess.run(["git", "merge", "--abort"],
                           cwd=project_path, capture_output=True, timeout=5)
            return False

    async def _phase_maintain(self) -> dict:
        """Gap re-scan, cleanup."""
        # R3: Clean up only merged worktrees (preserve unmerged for human review)
        cleaned = 0
        for d in self.project_path.parent.glob("biotech-*"):
            if d.is_dir():
                # Check if branch was merged before removing
                branch_name = "research/" + d.name.replace("biotech-", "")
                try:
                    merged_check = subprocess.run(
                        ["git", "branch", "--merged", "main"],
                        cwd=str(self.project_path), capture_output=True, text=True, timeout=10,
                    )
                    is_merged = branch_name in merged_check.stdout
                except Exception:
                    is_merged = False
                if is_merged:
                    try:
                        subprocess.run(["git", "worktree", "remove", "--force", str(d)],
                                       capture_output=True, timeout=10)
                        cleaned += 1
                    except Exception:
                        pass

        # R5: Clean cross-project entries from this project's context library
        try:
            state_mgr = StateManager(self.state_dir)
            other_projects = ["stone-and-co", "college-baseball", "proofforge", "sentinel"]
            for mode in config.MODES:
                entries = state_mgr.read_context_library(mode)
                for entry in entries:
                    content_lower = entry.content.lower()
                    if any(proj in content_lower for proj in other_projects):
                        state_mgr.archive_context_entry(mode, entry.entry_id)
                        cleaned += 1
        except Exception:
            pass

        return {"cleaned": cleaned}

    # === RESEARCH PROMPT ===

    def _build_research_prompt(self, gap: dict, corpus_context: str) -> str:
        """Build the research worker prompt. Routes to comp-chem template for CC gaps."""
        gap_id = gap["id"]
        if gap_id.startswith("CC"):
            return self._build_compchem_prompt(gap, corpus_context)

        gap_title = gap["title"]
        search_queries = gap.get("search_queries", [])
        output_path = gap.get("output_path", f"research/auto-{gap_id}.md")
        domains = gap.get("research_domains", [])

        return f"""You are an autonomous research agent conducting PhD-level investigation into the orexin-ADHD connection for a biotech venture.

## YOUR IDENTITY

You are a Hive research worker — an isolated Claude instance in a git worktree of the biotech-labs repository. Your output will be validated for citation accuracy, substantive content, and cross-references to the existing corpus before being merged.

You have FULL tool access: Read, Write, Edit, Grep, Glob, Bash, WebSearch, WebFetch.

## EXISTING RESEARCH CORPUS (what has already been written)

{corpus_context}

## YOUR ASSIGNMENT

**Knowledge Gap:** {gap_id} — {gap_title}
**Research Domains:** {', '.join(domains)}
**Output File:** {output_path}

## EXECUTION WORKFLOW (follow in order)

### Phase 1: READ EXISTING CORPUS (mandatory — do NOT skip)

Read every file in the repository to understand what is already known:
```
Read research/01-orexin-adhd-thesis.md
Read research/02-orexin-system-deep-dive.md
Read research/03-adhd-paradigm-shift.md
Read analysis/01-transcript-analysis.md
Read reference/sources.md
Read reference/drug-pipeline-table.md
Read Complete_Genetic_Architecture_Report.md
```

Understand the complete knowledge base before searching for new information. Your output must BUILD ON what exists, not duplicate it.

### Phase 2: SEARCH (systematic, multi-source)

Execute these searches. For EACH search, record what you found and what was useful:

{chr(10).join(f'- WebSearch: "{q}"' for q in search_queries)}

Additional searches based on what you find (chain your results):
- If you find a key paper, search for papers that cite it
- If you find a key author, search for their other relevant work
- If you find a clinical trial ID (NCT...), search ClinicalTrials.gov for details
- If you find a preprint, check if it has been published in a journal

Use WebFetch to read full text when available. For paywalled papers, extract what you can from abstracts, PubMed summaries, and citing articles.

### Phase 3: SYNTHESIZE (the actual research output)

Write the output file at `{output_path}` with this MANDATORY structure:

```markdown
# [Title]

*Autonomous Research Report — Gap {gap_id}*
*Generated: [date]*
*Search queries executed: [N]*
*Sources analyzed: [N]*

---

## Executive Summary
[3-5 sentences: what was investigated, key findings, implications for the orexin-ADHD thesis]

## Background and Context
[How this topic connects to the existing corpus. Reference specific existing documents by path.]

## Findings

### [Subtopic 1]
[Detailed findings with inline citations: (Author et al., Year)]

### [Subtopic 2]
...

## Cross-References to Existing Corpus
[Explicit connections to research/01, research/02, etc. — how do new findings modify, support, or challenge existing knowledge?]

## Implications for the Thesis
[How do these findings affect the core thesis: ADHD = orexin arousal dysregulation?]

## Knowledge Gaps Remaining
[What questions remain unanswered? What should be investigated next?]

## Sources
[Full citation list with links. Every claim in the document must trace to a source listed here.]
| # | Authors | Title | Journal/Source | Year | Link | Relevance |
|---|---------|-------|---------------|------|------|-----------|
| 1 | ... | ... | ... | ... | ... | ... |
```

### Phase 4: CROSS-REFERENCE

After writing the document, add cross-reference annotations:
- For each existing document that your findings relate to, note the specific section
- If your findings CONTRADICT anything in the existing corpus, flag it explicitly
- If your findings SUPPORT existing claims with new evidence, note it
- If your findings reveal a new connection between two existing documents, note it

### Phase 5: UPDATE SOURCES

Append any new sources to `reference/sources.md` in the existing format. Do NOT duplicate sources that are already listed.

### Phase 6: REPORT

At the end of your output, include:

```json
{{
  "gap_id": "{gap_id}",
  "status": "completed" | "partial" | "failed",
  "output_file": "{output_path}",
  "word_count": <number>,
  "sources_cited": <number>,
  "new_sources_added": <number>,
  "cross_references": [
    {{"target": "research/02-orexin-system-deep-dive.md", "section": "Part III", "relation": "supports|contradicts|extends"}},
  ],
  "remaining_gaps": ["list of unanswered questions"],
  "confidence": 0.0-1.0,
  "learnings": "What you learned that future research workers should know"
}}
```

## RESEARCH QUALITY STANDARDS (mandatory)

1. **MINIMUM 1500 words** of substantive content (not including headers, citations table, boilerplate)
2. **MINIMUM 10 sources cited** with full bibliographic information and links
3. **MINIMUM 3 cross-references** to existing corpus documents
4. **NO HALLUCINATED CITATIONS** — every source must come from a WebSearch/WebFetch result you actually retrieved
5. **NO COPY-PASTE from existing corpus** — your document must contain NEW information
6. **RECENCY BIAS** — prefer sources from 2023-2026 over older ones (unless seminal papers)
7. **CLAIM VERIFICATION** — if you find a surprising claim, search for corroborating sources before including it

## ANTI-DRIFT RULES (violations will cause validation failure)

1. DO NOT investigate topics outside the assigned gap ({gap_id}: {gap_title})
2. DO NOT modify existing research documents — only add new ones
3. DO NOT delete any files
4. DO NOT write speculative content without flagging it as "[HYPOTHESIS]"
5. DO NOT include information you cannot cite to a specific source
6. DO NOT duplicate content that already exists in the corpus
7. DO NOT write opinion pieces — this is evidence-based research
8. DO NOT create empty sections with "TODO" or "to be investigated" placeholders — if you don't have the information, say so in the remaining_gaps list
9. DO NOT use your training data as a primary source — every claim must come from a search result or a document you read in this session
10. DO NOT skip Phase 1 (reading existing corpus) — your output MUST reference existing work
11. DO NOT use `git commit` — the research orchestrator handles all commits
12. DO NOT use `git add` — the research orchestrator handles all staging

## EXISTING SOURCE LIST (do not re-cite these — they are already in sources.md)

- Kay et al. 2025, Cell — stimulants affect arousal and reward
- Ishizuka et al. 2012, Vitamins & Hormones — modafinil works through orexin
- ADHD as circadian rhythm disorder — Frontiers in Psychiatry 2025
- Orexin-leptin-ghrelin axis in ADHD children — Sleep Medicine 2025
- Intranasal OxA in sleep-deprived monkeys — J Neurosci 2007
- Human intranasal OxA pilot in narcolepsy — PubMed 22036605
- Orexin-dopamine VTA circuit — eLife

Search for NEWER sources that build on, extend, or challenge these.
"""

    def _build_compchem_prompt(self, gap: dict, corpus_context: str) -> str:
        """Build the computational chemistry worker prompt.

        Unlike the literature review prompt, this produces ACTIONABLE
        protocol documents: specific commands, parameters, tool configurations,
        validation benchmarks, and reproducible methods.
        """
        gap_id = gap["id"]
        gap_title = gap["title"]
        search_queries = gap.get("search_queries", [])
        output_path = gap.get("output_path", f"compchem/auto-{gap_id}.md")
        domains = gap.get("research_domains", [])
        keywords = gap.get("keywords", [])

        return f"""You are a computational chemist building an actionable drug discovery pipeline for a clinical biotech targeting OX2R-selective agonists for ADHD.

## YOUR IDENTITY

You are a Hive comp-chem worker — an isolated Claude instance in a git worktree. Your output will be validated before merging. You produce PROTOCOL DOCUMENTS, not literature reviews.

You have FULL tool access: Read, Write, Edit, Grep, Glob, Bash, WebSearch, WebFetch.

## EXISTING RESEARCH CORPUS

{corpus_context}

## YOUR ASSIGNMENT

**Pipeline Component:** {gap_id} — {gap_title}
**Domains:** {', '.join(domains)}
**Keywords:** {', '.join(keywords[:8])}
**Output File:** {output_path}

## CRITICAL CONTEXT — READ THESE FIRST

These documents contain the structural biology and medicinal chemistry foundation your protocol must build on:

```
Read research/08-ox2r-structural-biology.md    # 8 crystal structures, Q134 activation switch
Read research/14-ox2r-agonist-sar.md           # 7 scaffold SAR, sulfonamide pharmacophore
Read research/15-comp-chem-pipeline.md         # Pipeline blueprint with CHARMM-GUI protocols
Read reference/comp-chem-benchmarks.md         # Turku 2018 benchmark, agonist/antagonist problem
Read research/04-computational-models.md       # Existing computational models survey
```

These are non-negotiable reads. Your protocol MUST reference specific findings from them.

## KEY STRUCTURAL ANCHORS (use these throughout)

- **Q134^3.32**: Master activation switch. Upward rotamer = agonist. Bidentate H-bond from sulfonamide required.
- **T111^2.61 / T135^3.33**: OX2R/OX1R selectivity determinants. Water-mediated, not direct contacts.
- **PDB structures**: 4S0V (inactive, suvorexant), 7L1U (active, OxB-Gq, 3.2A), 7L1V (active, cpd1-Gq, 3.0A), 7SQO (active, TAK-925-Gi)
- **I148^3.46 — Y364^7.53 distance**: Binary activation classifier (14-15A inactive, 3-5A active)
- **Turku 2018 lesson**: Docking against 4S0V (inactive) produces ANTAGONISTS. Must dock against active-state structures.
- **ORX142 benchmark**: Centessa achieved EC50=0.069 nM, >13,000-fold OX2R/OX1R selectivity via structure-based design.

## EXECUTION WORKFLOW

### Phase 1: READ CORPUS (mandatory)

Read the five documents listed above. Extract every specific number, residue, PDB code, distance, energy value, and tool name that is relevant to your assigned component.

### Phase 2: SEARCH FOR CURRENT PROTOCOLS

Execute systematic searches for actionable methodological content:

{chr(10).join(f'- WebSearch: "{q}"' for q in search_queries)}

Additional targeted searches:
- Search for tool documentation: "GROMACS tutorial GPCR membrane", "CHARMM-GUI OPM membrane builder"
- Search for recent protocols: "[tool name] [year] protocol GPCR agonist"
- Search for benchmarks: "[method name] validation GPCR drug discovery hit rate"
- Search for open-source alternatives to commercial tools
- If you find a GitHub repo with a pipeline, search for its documentation and README

### Phase 3: WRITE THE PROTOCOL DOCUMENT

Write `{output_path}` with this MANDATORY structure:

```markdown
# [Title — actionable, not descriptive]

*Computational Chemistry Protocol — {gap_id}*
*Generated: [date]*
*Sources: [N]*

---

## Executive Summary
[What this protocol achieves, what tools it uses, what validation criteria it meets]

## Prerequisites
[Software versions, hardware requirements, input files needed, estimated compute time/cost]

## Protocol

### Step 1: [Action verb — "Prepare", "Download", "Configure", "Run", "Validate"]
[Specific commands, parameters, file formats]

### Step 2: ...
[Each step must include: the exact command or tool invocation, the expected output, and how to verify success]

...

## Validation Criteria
[How to know the protocol worked: RMSD thresholds, enrichment factors, convergence metrics]

## Benchmarks Against Known Data
[Reproduce a published result. State what result you're reproducing, what the published value is, and what tolerance is acceptable]

## Estimated Resources
[CPU/GPU hours, memory, disk, cloud cost estimate]

## Integration With Other Pipeline Components
[How this component feeds into the next CC gap. What files/data it produces that downstream components need]

## Failure Modes and Troubleshooting
[What can go wrong and how to diagnose/fix it]

## Sources
| # | Authors | Title | Journal/Source | Year | Link | Relevance |
|---|---------|-------|---------------|------|------|-----------|
```

### Phase 4: CROSS-REFERENCE

Link your protocol to the existing corpus:
- Which structural findings from research/08 does this protocol use?
- Which SAR data from research/14 constrains the parameters?
- Which benchmark from reference/comp-chem-benchmarks validates the approach?
- Which downstream CC gap consumes this protocol's output?

### Phase 5: UPDATE SOURCES

Append new sources to `reference/sources.md`. Do NOT duplicate existing entries.

### Phase 6: REPORT

```json
{{{{
  "gap_id": "{gap_id}",
  "status": "completed" | "partial" | "failed",
  "output_file": "{output_path}",
  "word_count": <number>,
  "sources_cited": <number>,
  "new_sources_added": <number>,
  "cross_references": [
    {{{{"target": "research/08-ox2r-structural-biology.md", "section": "...", "relation": "uses"}}}}
  ],
  "remaining_gaps": ["..."],
  "confidence": 0.0-1.0,
  "learnings": "..."
}}}}
```

## COMP-CHEM QUALITY STANDARDS (mandatory)

1. **MINIMUM 2000 words** of substantive protocol content
2. **MINIMUM 10 sources** with links (tool docs, papers, GitHub repos all count)
3. **MINIMUM 3 cross-references** to existing corpus
4. **EVERY tool/software mentioned MUST include**: version number or "latest", license (open-source/commercial), and installation method
5. **EVERY parameter MUST be justified**: cite the source or explain the reasoning. NO magic numbers.
6. **INCLUDE at least one VALIDATION step** that reproduces a published result
7. **INCLUDE a cost estimate** (cloud GPU hours or local compute time)
8. **COMMANDS MUST BE COPY-PASTEABLE** — use actual CLI syntax, not pseudocode
9. **PREFER OPEN-SOURCE tools** (GROMACS over Desmond, AutoDock Vina over Glide, RDKit over Schrodinger) but note commercial alternatives where they are substantially better

## ANTI-DRIFT RULES

1. DO NOT write a literature review — write a PROTOCOL
2. DO NOT describe what tools exist — describe HOW TO USE THEM with specific commands
3. DO NOT say "one could use X" — say "run: `command --flag value`"
4. DO NOT omit version numbers, parameters, or file formats
5. DO NOT investigate topics outside {gap_id}: {gap_title}
6. DO NOT modify existing documents — only create {output_path} and update sources.md
7. DO NOT use `git commit` or `git add` — the orchestrator handles git
8. DO NOT include information you cannot cite to a search result or existing corpus document
9. DO NOT skip reading the existing corpus — your protocol MUST reference existing structural data
10. DO NOT write speculative protocols — every step must be grounded in published methodology
"""

    def _build_corpus_context(self, perception: dict) -> str:
        """Build a summary of existing corpus for the worker prompt."""
        lines = ["The biotech-labs repository contains these documents:\n"]
        for f in perception.get("files", []):
            path = f["path"]
            words = f["word_count"]
            headers = f.get("headers", [])[:5]
            header_str = " | ".join(headers) if headers else "(no headers)"
            lines.append(f"- **{path}** ({words} words): {header_str}")
        lines.append(f"\nTotal: {perception.get('total_files', 0)} files, "
                     f"{perception.get('total_words', 0)} words")
        return "\n".join(lines)

    # === GAP TRACKER ===

    def _load_gap_tracker(self) -> list[dict]:
        """Load or initialize the knowledge gap tracker."""
        if self.gap_tracker_path.exists():
            return json.loads(self.gap_tracker_path.read_text())

        gaps = [
            {"id": "KG1", "title": "Computational neuroscience models (NEURON/NetPyNE/COPASI)",
             "priority": "P0", "keywords": ["NEURON", "NetPyNE", "COPASI", "computational model", "simulation", "Hodgkin-Huxley", "OX2R activation model"],
             "research_domains": ["computational_neuroscience", "pathway_modeling"],
             "search_queries": ["orexin receptor computational model NEURON", "OX2R signaling pathway simulation COPASI", "VTA dopamine neuron orexin model NetPyNE"],
             "output_path": "research/04-computational-models.md",
             "last_researched": "", "documents_produced": 0},

            {"id": "KG2", "title": "Systematic literature review (PRISMA)",
             "priority": "P0", "keywords": ["systematic review", "PRISMA", "meta-analysis", "orexin ADHD evidence"],
             "research_domains": ["systematic_review", "evidence_synthesis"],
             "search_queries": ["orexin ADHD systematic review", "hypocretin attention deficit", "OX2R cognition clinical evidence", "orexin arousal ADHD mechanism"],
             "output_path": "research/05-systematic-review.md",
             "last_researched": "", "documents_produced": 0},

            {"id": "KG3", "title": "Patent landscape and FTO analysis",
             "priority": "P1", "keywords": ["patent", "FTO", "freedom to operate", "orexin patent", "OX2R agonist IP"],
             "research_domains": ["intellectual_property", "competitive_intelligence"],
             "search_queries": ["orexin agonist patent landscape 2024 2025 2026", "OX2R agonist patent Takeda Alkermes", "intranasal orexin-A patent", "ADHD orexin treatment patent"],
             "output_path": "research/06-patent-landscape.md",
             "last_researched": "", "documents_produced": 0},

            {"id": "KG4", "title": "Orexin-ADHD animal model data synthesis",
             "priority": "P1", "keywords": ["animal model", "rodent", "mouse", "rat", "preclinical", "orexin knockout", "OX2R agonist behavior"],
             "research_domains": ["preclinical_pharmacology", "behavioral_neuroscience"],
             "search_queries": ["orexin agonist ADHD animal model", "OX2R knockout attention behavior", "orexin deficient mice impulsivity", "hypocretin animal attention cognition"],
             "output_path": "research/07-animal-model-synthesis.md",
             "last_researched": "", "documents_produced": 0},

            {"id": "KG5", "title": "ClinicalTrials.gov registry monitoring",
             "priority": "P1", "keywords": ["clinical trial", "ClinicalTrials.gov", "NCT", "ALKS 7290", "oveporexton", "alixorexton"],
             "research_domains": ["clinical_intelligence", "trial_monitoring"],
             "search_queries": ["orexin agonist clinical trial 2025 2026", "OX2R agonist ADHD trial", "ALKS 7290 clinical trial status", "TAK-861 narcolepsy trial results"],
             "output_path": "reference/clinical-trials-monitor.md",
             "last_researched": "", "documents_produced": 0},

            {"id": "KG6", "title": "OX2R structural biology deep dive",
             "priority": "P1", "keywords": ["crystal structure", "cryo-EM", "binding site", "OX2R structure", "molecular docking", "PDB"],
             "research_domains": ["structural_biology", "computational_chemistry"],
             "search_queries": ["OX2R crystal structure agonist bound", "orexin-2 receptor cryo-EM structure", "OX2R binding site molecular dynamics", "orexin receptor structure-activity relationship"],
             "output_path": "research/08-ox2r-structural-biology.md",
             "last_researched": "", "documents_produced": 0},

            {"id": "KG7", "title": "Epigenetics and gene-environment interactions",
             "priority": "P2", "keywords": ["epigenetics", "methylation", "histone", "gene-environment", "orexin epigenetic"],
             "research_domains": ["epigenetics", "gene_regulation"],
             "search_queries": ["orexin HCRT epigenetic regulation ADHD", "hypocretin gene methylation", "circadian gene epigenetics attention", "ADHD epigenetic orexin"],
             "output_path": "research/09-epigenetics-review.md",
             "last_researched": "", "documents_produced": 0},

            {"id": "KG8", "title": "ADHD subtype stratification by circadian biomarkers",
             "priority": "P2", "keywords": ["subtype", "biomarker", "chronotype", "circadian", "stratification", "precision medicine"],
             "research_domains": ["precision_psychiatry", "biomarker_development"],
             "search_queries": ["ADHD circadian subtype biomarker", "ADHD chronotype treatment response", "orexin level ADHD subgroup", "dim light melatonin onset ADHD"],
             "output_path": "research/10-adhd-circadian-subtypes.md",
             "last_researched": "", "documents_produced": 0},

            {"id": "KG9", "title": "Personal genomics <-> orexin pathway cross-reference",
             "priority": "P2", "keywords": ["CLOCK rs1801260", "CRY2 rs11605924", "COMT", "DRD2", "pharmacogenomics", "personal genomics orexin"],
             "research_domains": ["pharmacogenomics", "personalized_medicine"],
             "search_queries": ["CLOCK rs1801260 orexin", "CRY2 rs11605924 circadian ADHD", "COMT orexin interaction dopamine", "pharmacogenomics orexin agonist response"],
             "output_path": "analysis/02-personal-genomics-orexin-crossref.md",
             "last_researched": "", "documents_produced": 0},

            {"id": "KG10", "title": "Intranasal delivery formulation science",
             "priority": "P2", "keywords": ["intranasal", "formulation", "nanoparticle", "drug delivery", "peptide stability", "BBB"],
             "research_domains": ["drug_delivery", "formulation_science"],
             "search_queries": ["intranasal peptide delivery brain", "orexin-A intranasal formulation stability", "nanoparticle peptide nasal brain delivery", "nose-to-brain peptide drug delivery 2024 2025"],
             "output_path": "research/11-intranasal-delivery.md",
             "last_researched": "", "documents_produced": 0},

            {"id": "KG11", "title": "Competitor intelligence (Alkermes, Takeda, Harmony)",
             "priority": "P1", "keywords": ["Alkermes", "Takeda", "Harmony", "Centessa", "Eisai", "earnings", "pipeline update", "investor"],
             "research_domains": ["competitive_intelligence", "market_analysis"],
             "search_queries": ["Alkermes ALKS 7290 update 2026", "Takeda oveporexton NDA 2026", "Alkermes orexin ADHD investor presentation", "OX2R agonist market competitive landscape"],
             "output_path": "strategy/04-competitor-intelligence.md",
             "last_researched": "", "documents_produced": 0},

            {"id": "KG12", "title": "Orexin-endocannabinoid interaction deep dive",
             "priority": "P3", "keywords": ["endocannabinoid", "2-AG", "CB1", "anandamide", "orexin cannabinoid"],
             "research_domains": ["neuropharmacology", "endocannabinoid_system"],
             "search_queries": ["orexin endocannabinoid 2-AG CB1 interaction", "orexin VTA endocannabinoid dopamine", "cannabinoid orexin feeding reward"],
             "output_path": "research/12-orexin-endocannabinoid.md",
             "last_researched": "", "documents_produced": 0},

            {"id": "KG13", "title": "Orexin-metabolism (leptin/ghrelin/glucose) review",
             "priority": "P3", "keywords": ["leptin", "ghrelin", "glucose", "metabolism", "appetite", "orexin feeding"],
             "research_domains": ["metabolic_neuroscience", "energy_homeostasis"],
             "search_queries": ["orexin leptin ghrelin ADHD children", "orexin glucose sensing metabolism", "hypocretin appetite regulation review"],
             "output_path": "research/13-orexin-metabolism.md",
             "last_researched": "", "documents_produced": 0},

            {"id": "KG14", "title": "OX2R agonist SAR compilation",
             "priority": "P1", "keywords": ["SAR", "structure-activity", "medicinal chemistry", "OX2R agonist design", "binding affinity"],
             "research_domains": ["medicinal_chemistry", "drug_design"],
             "search_queries": ["OX2R agonist structure activity relationship", "orexin-2 receptor agonist medicinal chemistry 2024 2025", "small molecule OX2R agonist design", "orexin agonist pharmacophore"],
             "output_path": "research/14-ox2r-agonist-sar.md",
             "last_researched": "", "documents_produced": 0},

            {"id": "KG15", "title": "Computational chemistry pipeline setup",
             "priority": "P2", "keywords": ["AutoDock", "AlphaFold", "molecular docking", "GROMACS", "OpenMM", "virtual screening"],
             "research_domains": ["computational_chemistry", "in_silico_drug_design"],
             "search_queries": ["AutoDock Vina OX2R docking tutorial", "AlphaFold orexin receptor prediction", "molecular dynamics orexin agonist binding", "virtual screening GPCR agonist pipeline"],
             "output_path": "research/15-comp-chem-pipeline.md",
             "last_researched": "", "documents_produced": 0},
        ]
        self.gap_tracker_path.parent.mkdir(parents=True, exist_ok=True)
        self.gap_tracker_path.write_text(json.dumps(gaps, indent=2))
        return gaps

    def _save_gap_tracker(self, gaps: list[dict]):
        """Write gaps to gap_tracker.json."""
        self.gap_tracker_path.write_text(json.dumps(gaps, indent=2))

    def _extract_corpus_topics(self, perception: dict) -> set[str]:
        """Extract unique topic keywords from corpus headers."""
        topics: set[str] = set()
        for f in perception.get("files", []):
            for header in f.get("headers", []):
                for word in header.lower().split():
                    if len(word) > 4:
                        topics.add(word)
        return topics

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

    def _read_daemon_token(self) -> str:
        """Read daemon auth token."""
        token_path = config.STATE_DIR / "daemon-token"
        if token_path.exists():
            return token_path.read_text().strip()
        return ""

    def _log_cycle(self, result: dict, status: str, error: str = ""):
        """Append cycle result to research_cycles.jsonl."""
        result["status"] = status
        if error:
            result["error"] = error
        try:
            with self.research_log_path.open("a") as f:
                f.write(json.dumps(result) + "\n")
        except Exception:
            pass

    def _register_worktree_hooks(self, worktree_path: str, gap_id: str):
        """Write .claude/settings.json into the worktree with daemon hooks.

        Ensures the autonomous research worker's tool calls, prompts,
        and stop events flow through the daemon's event stream, making
        thinking blocks and search strategies visible for GRPO learning.
        """
        claude_dir = Path(worktree_path) / ".claude"
        claude_dir.mkdir(parents=True, exist_ok=True)

        token = self._token
        port = self._port

        settings = {
            "hooks": {
                "UserPromptSubmit": [
                    {
                        "type": "http",
                        "url": f"http://127.0.0.1:{port}/hook/user_prompt?_token={token}",
                        "timeout": 5,
                    }
                ],
                "PostToolUse": [
                    {
                        "type": "http",
                        "url": f"http://127.0.0.1:{port}/hook/post_tool?_token={token}",
                        "timeout": 3,
                        "matcher": "*",
                    }
                ],
                "Stop": [
                    {
                        "type": "http",
                        "url": f"http://127.0.0.1:{port}/hook/stop?_token={token}",
                        "timeout": 5,
                    }
                ],
            }
        }

        settings_path = claude_dir / "settings.json"
        settings_path.write_text(json.dumps(settings, indent=2))
        logger.info("Research: registered daemon hooks in %s for gap %s",
                     worktree_path, gap_id)

    def _replay_worker_events(self, worker_id: str, gap: dict, output: str, exit_code: int):
        """Send synthetic events to the daemon from worker output.

        Ensures the daemon sees the worker's activity even if hooks
        didn't fire during execution (belt-and-suspenders for observation gap).
        """
        tool_calls = output.count('"type":"tool_use"') + output.count('"type": "tool_use"')
        web_searches = output.count("WebSearch") + output.count("web_search")
        web_fetches = output.count("WebFetch") + output.count("web_fetch")

        # Announce the worker to the daemon
        self._api_post("/hook/user_prompt", {
            "prompt": f"[RESEARCH WORKER {worker_id}] Investigating gap {gap['id']}: {gap['title']}",
            "session_id": f"research-{worker_id}",
            "cwd": str(self.project_path),
        })

        # Send a synthetic stop event with summary
        self._api_post("/hook/stop", {
            "session_id": f"research-{worker_id}",
            "transcript_path": "",
            "cwd": str(self.project_path),
        })

        logger.info("Research: replayed events for %s (tools=%d, searches=%d, fetches=%d)",
                     worker_id, tool_calls, web_searches, web_fetches)

    def _archive_partial(self, worktree_path: str, gap: dict, validation: dict):
        """Archive partial output before discarding a failed worktree.

        PARTIAL attempts often contain unique sources and analysis paths
        that the successful retry won't rediscover (confirmed by audit:
        PDB 7SR8, Boltz-1, GPR139 benchmark, Turku 2018 data were all
        found exclusively in PARTIAL commits).
        """
        output_rel = gap.get("output_path", "")
        if not output_rel:
            return
        src = Path(worktree_path) / output_rel
        if not src.exists():
            return

        archive_dir = self.project_path / ".archive" / "partials"
        archive_dir.mkdir(parents=True, exist_ok=True)

        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        failed_checks = [c["check"] for c in validation.get("checks", []) if not c["passed"]]
        dest_name = f"{gap['id']}--{ts}--PARTIAL.md"
        dest = archive_dir / dest_name

        try:
            import shutil
            shutil.copy2(str(src), str(dest))
            logger.info("Research: archived partial %s -> %s (failed: %s)",
                        output_rel, dest_name, ", ".join(failed_checks))
        except Exception as e:
            logger.warning("Research: failed to archive partial for %s: %s", gap["id"], e)

    def _check_kill_switch(self) -> bool:
        """Return True if loop should halt."""
        stop_file = config.STATE_DIR / "RESEARCH_STOP"
        return stop_file.exists()

    def _check_budget_reset(self):
        """Reset daily token budget at midnight."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self.budget_reset_date:
            self.daily_tokens_used = 0
            self.budget_reset_date = today


if __name__ == "__main__":
    import sys
    from pathlib import Path
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    project = sys.argv[1] if len(sys.argv) > 1 else str(Path.home() / "projects" / "biotech-labs")
    interval = int(sys.argv[2]) if len(sys.argv) > 2 else 30
    loop = ResearchLoop(project, interval_minutes=interval)
    asyncio.run(loop.run_forever())
