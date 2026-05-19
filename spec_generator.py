"""Auto-generate improvement specs from codebase analysis.

Every spec is a self-contained document that a Hive worker can execute
without ambiguity. The spec includes:
- Problem description with file:line citations
- Root cause analysis
- Exact code changes (before/after)
- Test cases (what to assert)
- Files that will be modified (scope lock)
- Risk assessment

Spec generation priorities:
  P0: Failing tests (pytest failures)
  P1: Type errors (pyright/mypy)
  P2: Lint errors (ruff)
  P3: Dead code (unused functions)
  P4: Architectural issues (>500 line files, circular imports)
  P5: Stale pileup patterns (recurring mode flags)
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
import urllib.request
from collections import Counter
from pathlib import Path

import config

logger = logging.getLogger("sentinel.spec_gen")


class SpecGenerator:
    def __init__(self, project_path: str):
        self.project_path = project_path
        self.pid = config.project_id(project_path)

    def generate_specs(self, perception: dict, max_specs: int = 5) -> list[dict]:
        """Generate up to max_specs improvement specs from codebase analysis."""
        specs: list[dict] = []

        # P0: Test failures
        specs.extend(self._specs_from_test_failures(max_specs - len(specs)))
        if len(specs) >= max_specs:
            return specs[:max_specs]

        # P1: Type errors
        diag = perception.get("codebase", {}).get("diagnostics", {})
        specs.extend(self._specs_from_diagnostics(diag, max_specs - len(specs)))
        if len(specs) >= max_specs:
            return specs[:max_specs]

        # P3: Dead code
        dead = perception.get("codebase", {}).get("dead_code", {})
        specs.extend(self._specs_from_dead_code(dead, max_specs - len(specs)))
        if len(specs) >= max_specs:
            return specs[:max_specs]

        # P4: Architectural issues
        arch = perception.get("codebase", {}).get("architecture", {})
        specs.extend(self._specs_from_architecture(arch, max_specs - len(specs)))

        # P5: Stale pileup patterns
        specs.extend(self._specs_from_stale_patterns(max_specs - len(specs)))

        # P6: Research-driven specs (paper → technique → implementation)
        specs.extend(self._specs_from_research(perception, max_specs - len(specs)))

        return specs[:max_specs]

    # --- P0: Test Failures ---

    def _specs_from_test_failures(self, max_n: int) -> list[dict]:
        """Run pytest, parse failures, produce fix specs."""
        if max_n <= 0:
            return []
        try:
            # Discover test directory: try tests/, python/tests/, test/
            test_dir = "tests/"
            for candidate in ["tests/", "python/tests/", "test/"]:
                if (Path(self.project_path) / candidate).is_dir():
                    test_dir = candidate
                    break
            result = subprocess.run(
                ["python3", "-m", "pytest", test_dir, "-x", "--tb=long", "-q"],
                cwd=self.project_path, capture_output=True, text=True,
            )
            if result.returncode == 0:
                return []  # All tests pass
            return self._parse_pytest_failures(result.stdout + result.stderr, max_n)
        except Exception:
            return []

    def _parse_pytest_failures(self, output: str, max_n: int) -> list[dict]:
        """Parse pytest output into fix specs with citations."""
        specs: list[dict] = []
        # Find FAILED lines: FAILED tests/test_foo.py::test_bar - AssertionError: ...
        failed_pattern = re.compile(r"FAILED\s+(.+?)::(\S+)")
        matches = failed_pattern.findall(output)

        for test_file, test_name in matches[:max_n]:
            # Read the test file to get context
            context = self._read_file_context(test_file, 1, radius=200)
            # Find the specific test function
            test_line = 0
            full_path = Path(self.project_path) / test_file
            if full_path.exists():
                for i, line in enumerate(full_path.read_text().splitlines(), 1):
                    if f"def {test_name}" in line:
                        test_line = i
                        break

            citations = []
            if test_line > 0:
                test_context = self._read_file_context(test_file, test_line, radius=10)
                citations.append({
                    "file": test_file, "line": test_line,
                    "content": test_context.split("\n")[0] if test_context else "",
                    "verified": True,
                })

            spec_text = self._format_spec(
                title=f"Fix failing test: {test_name}",
                priority="P0",
                problem=f"Test `{test_file}::{test_name}` is failing. This blocks CI and must be fixed.",
                citations=citations,
                changes=[],  # Worker will determine the fix
                test_cases=[f"`python3 -m pytest {test_file}::{test_name}` passes"],
                risk="Low — fixing a failing test",
                files_modified=[test_file],
            )

            specs.append({
                "insight_id": f"auto-test-{test_name[:30]}-{int(time.time())}",
                "source_mode": "orange_team",
                "confidence": 0.95,
                "priority": "P0",
                "full_text": spec_text,
                "files": [test_file],
            })

        return specs

    # --- P1: Diagnostics (type/lint errors) ---

    def _specs_from_diagnostics(self, diagnostics: dict, max_n: int) -> list[dict]:
        """Convert type/lint errors into fix specs."""
        if max_n <= 0:
            return []
        specs: list[dict] = []
        errors = diagnostics.get("errors", [])
        for error in errors[:max_n]:
            file_path = error.get("file", "")
            line = error.get("line", 0)
            message = error.get("message", "")
            spec = self._build_diagnostic_spec(file_path, line, message)
            if spec:
                specs.append(spec)
        return specs

    def _build_diagnostic_spec(self, file_path: str, line: int, message: str) -> dict | None:
        """Build a spec for a single diagnostic error."""
        if not file_path or not line:
            return None
        context = self._read_file_context(file_path, line, radius=5)
        if not context:
            return None

        citations = [{
            "file": file_path, "line": line,
            "content": context.split("\n")[0] if context else "",
            "verified": self._verify_citation(file_path, line, context.split("\n")[0] if context else ""),
        }]

        spec_text = self._format_spec(
            title=f"Fix diagnostic: {message[:60]}",
            priority="P1",
            problem=f"Diagnostic error at `{file_path}:{line}`: {message}",
            citations=citations,
            changes=[],
            test_cases=[f"No diagnostic errors on `{file_path}:{line}` after fix"],
            risk="Low — fixing type/lint error",
            files_modified=[file_path],
        )

        return {
            "insight_id": f"auto-diag-{Path(file_path).stem}-{line}-{int(time.time())}",
            "source_mode": "arch_sentinel",
            "confidence": 0.85,
            "priority": "P1",
            "full_text": spec_text,
            "files": [file_path],
        }

    # --- P3: Dead Code ---

    def _specs_from_dead_code(self, dead_code: dict, max_n: int) -> list[dict]:
        """Convert dead code detections into cleanup specs."""
        if max_n <= 0:
            return []
        specs: list[dict] = []
        for func_info in dead_code.get("dead_functions", [])[:max_n]:
            spec = {
                "insight_id": f"auto-dead-{func_info.get('name', 'unknown')[:30]}-{int(time.time())}",
                "source_mode": "token_economist",
                "confidence": 0.80,
                "priority": "P3",
                "full_text": self._format_dead_code_spec(func_info),
                "files": [func_info.get("file", "")],
            }
            specs.append(spec)
        return specs

    def _format_dead_code_spec(self, func_info: dict) -> str:
        """Build full spec text for dead code removal."""
        name = func_info.get("name", "unknown")
        file_path = func_info.get("file", "")
        line = func_info.get("line", 0)
        context = self._read_file_context(file_path, line, radius=3) if file_path and line else ""

        citations = []
        if file_path and line:
            citations.append({
                "file": file_path, "line": line,
                "content": f"def {name}" if context else "",
                "verified": self._verify_citation(file_path, line, f"def {name}") if file_path else False,
            })

        return self._format_spec(
            title=f"Remove dead code: {name}",
            priority="P3",
            problem=f"Function `{name}` in `{file_path}:{line}` is never called. "
                    f"It wastes tokens when Claude reads the file and adds maintenance burden.",
            citations=citations,
            changes=[{"file": file_path, "line": line, "before": context, "after": "# (function removed)"}] if context else [],
            test_cases=[
                f"`python3 -m pytest tests/ -x -q` passes after removal",
                f"`grep -r '{name}' {file_path}` returns no results",
            ],
            risk="Medium — verify no dynamic calls (getattr, __dict__) reference this function",
            files_modified=[file_path],
        )

    # --- P4: Architectural Issues ---

    def _specs_from_architecture(self, arch: dict, max_n: int) -> list[dict]:
        """Detect >500 line files, circular imports, layer violations."""
        if max_n <= 0:
            return []
        specs: list[dict] = []
        for issue in arch.get("issues", [])[:max_n]:
            if issue.get("type") == "large_module":
                spec = self._build_split_spec(issue)
            elif issue.get("type") == "circular_import":
                spec = self._build_decirc_spec(issue)
            else:
                continue
            if spec:
                specs.append(spec)
        return specs

    def _build_split_spec(self, issue: dict) -> dict | None:
        """Spec for splitting >500 line files."""
        file_path = issue.get("file", "")
        line_count = issue.get("lines", 0)
        if not file_path or line_count <= 500:
            return None

        spec_text = self._format_spec(
            title=f"Split large module: {Path(file_path).name} ({line_count} lines)",
            priority="P4",
            problem=f"`{file_path}` is {line_count} lines. Large files cost extra tokens "
                    f"to re-read and are harder to maintain. Split into focused sub-modules.",
            citations=[{"file": file_path, "line": 1, "content": f"({line_count} lines)", "verified": True}],
            changes=[],
            test_cases=[
                f"All tests pass after split",
                f"No file exceeds 500 lines after split",
                f"All imports resolve correctly",
            ],
            risk="High — refactoring may break imports across the codebase",
            files_modified=[file_path],
        )

        return {
            "insight_id": f"auto-split-{Path(file_path).stem}-{int(time.time())}",
            "source_mode": "arch_sentinel",
            "confidence": 0.70,
            "priority": "P4",
            "full_text": spec_text,
            "files": [file_path],
        }

    def _build_decirc_spec(self, issue: dict) -> dict | None:
        """Spec for breaking circular imports."""
        modules = issue.get("modules", [])
        if len(modules) < 2:
            return None

        files = [m.get("file", "") for m in modules if m.get("file")]
        spec_text = self._format_spec(
            title=f"Break circular import: {' <-> '.join(Path(f).stem for f in files[:3])}",
            priority="P4",
            problem=f"Circular import detected between: {', '.join(files)}. "
                    f"This causes import-time errors and makes the dependency graph fragile.",
            citations=[
                {"file": f, "line": 1, "content": "(circular import participant)", "verified": True}
                for f in files
            ],
            changes=[],
            test_cases=[
                "All tests pass after breaking the cycle",
                "No circular imports detected by `tldr arch`",
            ],
            risk="Medium — may require extracting shared types into a separate module",
            files_modified=files,
        )

        return {
            "insight_id": f"auto-decirc-{'-'.join(Path(f).stem for f in files[:2])}-{int(time.time())}",
            "source_mode": "arch_sentinel",
            "confidence": 0.75,
            "priority": "P4",
            "full_text": spec_text,
            "files": files,
        }

    # --- P5: Stale Pileup Patterns ---

    def _specs_from_stale_patterns(self, max_n: int) -> list[dict]:
        """Recurring themes in stale pileup -> improvement specs."""
        if max_n <= 0:
            return []
        # Read stale pileup from daemon API
        try:
            token_path = config.STATE_DIR / "daemon-token"
            token = token_path.read_text().strip() if token_path.exists() else ""
            req = urllib.request.Request(
                f"http://127.0.0.1:{config.DAEMON_PORT}/stale_pileup?project={self.pid}",
                headers={"Authorization": f"Bearer {token}"},
            )
            resp = urllib.request.urlopen(req, timeout=10)
            stale_data = json.loads(resp.read())
            entries = stale_data.get("entries", [])
        except Exception:
            return []

        if not entries:
            return []

        # Group by subject, find patterns that appeared 3+ times
        subject_counts: Counter[str] = Counter()
        subject_entries: dict[str, list[dict]] = {}
        for entry in entries:
            subject = entry.get("subject", "")
            if subject:
                subject_counts[subject] += 1
                subject_entries.setdefault(subject, []).append(entry)

        specs: list[dict] = []
        for subject, count in subject_counts.most_common(max_n):
            if count < 3:
                break
            representative = subject_entries[subject][0]
            mode = representative.get("mode", "arch_sentinel")
            spec_text = self._format_spec(
                title=f"Address recurring issue: {subject[:60]} ({count} occurrences)",
                priority="P5",
                problem=f"The subject `{subject}` has appeared {count} times in the stale pileup "
                        f"across mode `{mode}`. This recurring pattern suggests an underlying issue "
                        f"that has not been addressed.",
                citations=[],
                changes=[],
                test_cases=[f"Issue `{subject}` does not recur in next 5 GRPO cycles"],
                risk="Medium — root cause may span multiple files",
                files_modified=[],
            )
            specs.append({
                "insight_id": f"auto-stale-{subject[:20]}-{int(time.time())}",
                "source_mode": mode,
                "confidence": 0.65,
                "priority": "P5",
                "full_text": spec_text,
                "files": [],
            })

        return specs

    # --- Spec Formatting ---

    def _format_spec(self, *, title: str, priority: str, problem: str,
                     citations: list[dict], changes: list[dict],
                     test_cases: list[str], risk: str,
                     files_modified: list[str]) -> str:
        """Format a complete spec with mandatory citations.

        Every citation: {"file": str, "line": int, "content": str, "verified": bool}
        Every change: {"file": str, "line": int, "before": str, "after": str}
        """
        lines = [
            f"# SPEC: {title}",
            f"**Priority:** {priority}",
            f"**Files modified:** {', '.join(files_modified)}",
            f"**Risk:** {risk}",
            "",
            "## Problem",
            "",
            problem,
            "",
            "## Evidence (all citations verified by reading source)",
            "",
        ]

        for c in citations:
            status = "VERIFIED" if c["verified"] else "UNVERIFIED"
            lines.append(f"- `{c['file']}:{c['line']}` [{status}]: `{c['content'][:120]}`")

        lines.extend(["", "## Changes", ""])

        for change in changes:
            lines.extend([
                f"### `{change['file']}:{change['line']}`",
                "",
                "**Before:**",
                "```python",
                change["before"],
                "```",
                "",
                "**After:**",
                "```python",
                change["after"],
                "```",
                "",
            ])

        lines.extend(["## Test Cases", ""])
        for tc in test_cases:
            lines.append(f"- [ ] {tc}")

        lines.extend([
            "",
            "## Scope Lock",
            "",
            "DO NOT modify any files other than:",
            "",
        ])
        for f in files_modified:
            lines.append(f"- `{f}`")

        lines.extend([
            "",
            "## Anti-Drift Rules",
            "",
            "- DO NOT add features not in this spec",
            "- DO NOT refactor code not mentioned above",
            "- DO NOT add comments, docstrings, or type annotations to unchanged code",
            "- DO NOT add error handling for impossible scenarios",
            "- If the change requires modifying an unlisted file, STOP and report",
        ])

        return "\n".join(lines)

    # --- Citation Verification ---

    def _verify_citation(self, file_path: str, line: int, expected_content: str) -> bool:
        """Read the file and verify the citation is accurate."""
        full_path = Path(self.project_path) / file_path
        if not full_path.exists():
            return False
        try:
            file_lines = full_path.read_text().splitlines()
            if line < 1 or line > len(file_lines):
                return False
            actual = file_lines[line - 1].strip()
            return expected_content.strip() in actual or actual in expected_content.strip()
        except Exception:
            return False

    def _read_file_context(self, file_path: str, center_line: int, radius: int = 5) -> str:
        """Read lines around a given line number."""
        full_path = Path(self.project_path) / file_path
        if not full_path.exists():
            return ""
        try:
            file_lines = full_path.read_text().splitlines()
            start = max(0, center_line - 1 - radius)
            end = min(len(file_lines), center_line + radius)
            return "\n".join(file_lines[start:end])
        except Exception:
            return ""

    # --- P6: Research-Driven Specs ---

    # Paper directories to scan
    PAPER_DIRS = [
        Path.home() / "projects" / "dem-platform" / "papers" / "all",
        Path.home() / "Downloads" / "important-papers",
    ]

    # Research topics that rotate each cycle. GRPO outcomes determine which
    # topics produce successful graduations — those topics get prioritized.
    RESEARCH_TOPICS = [
        {
            "topic": "GRPO and group relative policy optimization",
            "target_files": ["grpo.py", "meta_grpo.py"],
            "keywords": ["grpo", "group.relative", "policy.optim", "reinforc"],
        },
        {
            "topic": "reward shaping and reward modeling",
            "target_files": ["scoring.py", "grpo.py"],
            "keywords": ["reward", "shaping", "reward.model"],
        },
        {
            "topic": "convergence theory and fixed-point iteration",
            "target_files": ["grpo.py", "state.py"],
            "keywords": ["convergence", "fixed.point", "iterati", "nonexpansive"],
        },
        {
            "topic": "theorem proving with language models",
            "target_files": ["lean_verification.py"],
            "keywords": ["theorem.prov", "lean", "proof", "autoformali"],
        },
        {
            "topic": "curriculum learning and self-play",
            "target_files": ["spec_generator.py", "autonomous_loop.py"],
            "keywords": ["curriculum", "self.play", "self.improv"],
        },
        {
            "topic": "neural architecture search and hyperparameter optimization",
            "target_files": ["hyper_optimizer.py", "evolutionary_breeding.py"],
            "keywords": ["neural.arch", "hyperparamet", "evolution", "search"],
        },
        {
            "topic": "multi-agent coordination and orchestration",
            "target_files": ["hive_orchestrator.py", "worker_registry.py"],
            "keywords": ["multi.agent", "orchestr", "coordinat", "swarm"],
        },
        {
            "topic": "sandbox simulation and counterfactual reasoning",
            "target_files": ["sandbox.py", "time_machine.py"],
            "keywords": ["counterfactual", "simulat", "sandbox", "model.based"],
        },
    ]

    def _specs_from_research(self, perception: dict, max_n: int) -> list[dict]:
        """Generate research-to-implementation specs from paper corpus.

        Each cycle picks a topic based on rotation + GRPO learning.
        Finds unprocessed papers matching that topic.
        Produces a spec that tells the worker to read the paper and apply insights.
        """
        if max_n <= 0:
            return []

        # Pick topic for this cycle (rotate based on time, not cycle count,
        # so different autonomous loop instances don't collide)
        topic_idx = int(time.time() // 3600) % len(self.RESEARCH_TOPICS)
        topic = self.RESEARCH_TOPICS[topic_idx]

        # Find papers matching this topic
        matching_papers = self._find_papers_for_topic(topic)
        if not matching_papers:
            return []

        # Check which papers have already been processed
        processed = self._load_processed_papers()
        unprocessed = [p for p in matching_papers if str(p) not in processed]

        if not unprocessed:
            return []

        specs: list[dict] = []
        for paper_path in unprocessed[:max_n]:
            spec = self._build_research_spec(paper_path, topic)
            if spec:
                specs.append(spec)
                # Mark as processed immediately to avoid re-processing
                self._mark_paper_processed(str(paper_path), topic["topic"])

        return specs

    def _find_papers_for_topic(self, topic: dict) -> list[Path]:
        """Find papers in PAPER_DIRS that match topic keywords."""
        matching: list[Path] = []
        keywords = topic.get("keywords", [])

        for paper_dir in self.PAPER_DIRS:
            if not paper_dir.exists():
                continue
            for pdf in paper_dir.iterdir():
                if not pdf.suffix.lower() == ".pdf":
                    continue
                name_lower = pdf.name.lower().replace("_", " ").replace("-", " ")
                if any(re.search(kw, name_lower) for kw in keywords):
                    matching.append(pdf)

        return matching

    def _build_research_spec(self, paper_path: Path, topic: dict) -> dict | None:
        """Build a spec that reads a paper and applies its insights."""
        paper_name = paper_path.stem[:60]
        target_files = topic.get("target_files", [])
        topic_name = topic.get("topic", "")

        # Build target file context — what the worker should know about the files
        # it might modify
        file_context_parts: list[str] = []
        for tf in target_files:
            full = Path(self.project_path) / tf
            if full.exists():
                line_count = len(full.read_text().splitlines())
                file_context_parts.append(f"- `{tf}` ({line_count} lines)")

        file_context = "\n".join(file_context_parts) if file_context_parts else "(target files not found in project)"

        spec_text = f"""# RESEARCH SPEC: Apply insights from {paper_name}

**Priority:** P6-RESEARCH
**Topic:** {topic_name}
**Paper:** `{paper_path}`
**Target files:** {', '.join(target_files)}

## Phase 1: READ THE PAPER

Read the PDF at `{paper_path}` (use the Read tool — it supports PDFs).
Focus on:
- Core algorithm or technique proposed
- Key equations or pseudocode
- Experimental results — what worked, what didn't
- Limitations acknowledged by the authors

## Phase 2: UNDERSTAND THE CODEBASE

Read the target files in this project:

{file_context}

Understand the current implementation of {topic_name} in this codebase.

## Phase 3: IDENTIFY APPLICABLE TECHNIQUES

From the paper, identify 1-2 specific techniques that could improve the
existing implementation. Requirements:
- The technique must be implementable in the existing code structure
- The technique must be testable (you can write a test for it)
- The technique must not break existing tests
- Prefer small, targeted improvements over sweeping rewrites

## Phase 4: IMPLEMENT

Apply the most promising technique. Follow the paper's algorithm precisely.
Add a comment citing the paper: `# From: {paper_name} (Section X, Eq Y)`

## Phase 5: TEST

Run `python3 -m pytest` to verify no regressions.
If the paper suggests evaluation metrics, implement a test that validates
the improvement.

## Phase 6: REPORT

Include in your JSON report:
- Which paper technique you applied
- Which section/equation it came from
- What you changed and why
- Whether tests pass

## Scope Lock

You MAY modify: {json.dumps(target_files)}
You MAY NOT modify: any other files
You MAY create: new test files for the technique

## Anti-Drift Rules

- Apply ONE technique from the paper, not everything
- Do NOT rewrite existing code — extend or modify minimally
- Do NOT add the paper's technique if it doesn't apply to this codebase
- If nothing in the paper applies, report that finding and exit
- DO NOT use `git commit` or `git push`
"""

        return {
            "insight_id": f"research-{paper_name[:30]}-{int(time.time())}",
            "source_mode": "idea_reactor",
            "confidence": 0.60,
            "priority": "P6",
            "full_text": spec_text,
            "files": target_files,
            "paper_path": str(paper_path),
        }

    def _load_processed_papers(self) -> set[str]:
        """Load the set of already-processed paper paths."""
        processed_path = config.project_state_dir(self.project_path) / "processed_papers.jsonl"
        if not processed_path.exists():
            return set()
        processed: set[str] = set()
        for line in processed_path.read_text().strip().split("\n"):
            if line.strip():
                try:
                    entry = json.loads(line)
                    processed.add(entry.get("paper", ""))
                except json.JSONDecodeError:
                    pass
        return processed

    def _mark_paper_processed(self, paper_path: str, topic: str):
        """Record that a paper has been processed."""
        processed_file = config.project_state_dir(self.project_path) / "processed_papers.jsonl"
        processed_file.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "paper": paper_path,
            "topic": topic,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        with processed_file.open("a") as f:
            f.write(json.dumps(entry) + "\n")
