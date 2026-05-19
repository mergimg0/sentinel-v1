"""Karpathy AutoResearch loop for Sentinel.

Periodically reads the insight_miner's context library and event log,
identifies recurring patterns, unsolved problems, and knowledge gaps,
generates research queries, and feeds results back as research_finding
entries in the context library.

The Karpathy loop pattern: observe → hypothesize → research → validate → integrate

Per SPEC_AUTORESEARCH_SPLIT.md (2026-04-27): the loop is split into a per-project
flow (`run_cycle`) covering Patterns 1/2/4, and a cross-project flow
(`run_cross_project_cycle`) covering Patterns 3/5/6/7/8. The per-project flow
issues NO subprocess and walks NO registry; the cross-project flow walks the
registry exactly once per cycle (was N×N pre-split). Cross-project findings
are tagged with their **source** project pid via a canonical `project:<pid>`
tag, and the orchestrator fans out via `_integrate(target_state=...)` so each
finding lands in its source project's context library — closing the
source-project routing bug at the prior `autoresearch.py:358-365`.

This is a constrained autoresearch SOS (Gashi, 2026):
- Policy space: the set of research queries (growing library)
- Evaluator: research finding recall/usefulness rate
- Update: append findings (monotone)
- Constraint: max findings per cycle
"""

from __future__ import annotations

import json as _json
import logging
import re as _re
import subprocess
from pathlib import Path as _Path
from typing import Optional

from models import ContextEntry
from state import StateManager
import config

logger = logging.getLogger("sentinel")


def _word_overlap(a: str, b: str) -> float:
    words_a = set(a.lower().split())
    words_b = set(b.lower().split())
    if not words_a or not words_b:
        return 0.0
    return len(words_a & words_b) / max(len(words_a), len(words_b))


def _pid_from_state(state: StateManager) -> Optional[str]:
    """Derive project pid from a StateManager's state_dir.

    By convention, project state dirs live at `STATE_DIR/projects/<pid>/` so
    `state_dir.name` IS the pid. This avoids the prior `state_dir.parent.parent
    → config.project_id()` chain which collapsed all projects to the same hash.
    Falls back to `config.project_id(str(state.state_dir.parent.parent))` for
    paths that don't follow the projects/<pid>/ layout.
    """
    try:
        sd = state.state_dir
        # Canonical layout: <STATE_DIR>/projects/<pid>/
        if sd.parent.name == "projects":
            return sd.name
        # Fallback (legacy / unconventional layout)
        return config.project_id(str(sd.parent.parent))
    except Exception:
        return None


# Tautology filter — preserved verbatim from pre-split _integrate (OT audit WS5).
_TAUTOLOGY_PATTERNS = [
    r"has \d+ iterations but convergence gap is still",
    r"^Mode \w+.* has \d+ GRPO iterations$",
    r"weight .* is near the floor",
    r"zero context library entries",
    r"^Mode \w+.* weight .* at \d+\.\d+ is (?:near|below|above)",
    r"still at \d+\.\d+",
    r"has been stuck",
    r"no .* entries for \d+ iterations",
]


class AutoResearchLoop:
    """Karpathy-style research loop for Sentinel."""

    def __init__(
        self,
        state_manager: StateManager,
        max_findings_per_cycle: int = 5,
    ):
        self.state = state_manager
        self.max_findings = max_findings_per_cycle
        self.cycle_count = 0

    # ------------------------------------------------------------------
    # Per-project flow (Patterns 1, 2, 4)
    # ------------------------------------------------------------------

    def run_cycle(self) -> list[dict]:
        """Run one PER-PROJECT research cycle: observe_self → hypothesize_self → integrate.

        Issues NO subprocess and walks NO registry. The cross-project patterns
        (3, 5, 6, 7, 8) are handled by `run_cross_project_cycle`.
        """
        self.cycle_count += 1
        observations = self._observe_self(self.state)
        hypotheses = self._hypothesize_self(observations)
        findings = self._integrate(hypotheses)
        return findings

    def _observe_self(self, state: StateManager) -> dict:
        """Gather per-project observations from event log + context libraries + GRPO.

        No registry walk, no subprocess. Returns recent_events, context_entries,
        grpo_state for ONE project.
        """
        observations: dict = {
            "recent_events": [],
            "context_entries": {},
            "grpo_state": {},
        }

        events = state.read_recent_events(n=50)
        observations["recent_events"] = events

        for mode in config.MODES:
            entries = state.read_context_library(mode)
            observations["context_entries"][mode] = [
                {"content": e.content, "type": e.entry_type, "confidence": e.confidence, "tags": e.tags}
                for e in entries
            ]

        for mode in config.MODES:
            sos = state.load_sos(mode)
            observations["grpo_state"][mode] = {
                "iteration": sos.iteration,
                "convergence_gap": sos.convergence_gap,
                "weights": sos.weights,
            }

        return observations

    def _hypothesize_self(self, observations: dict) -> list[dict]:
        """Patterns 1, 2, 4 — per-project. No project: tag set here; _integrate fills it."""
        hypotheses: list[dict] = []
        events = observations["recent_events"]

        # Pattern 1: Repeated corrections on similar topics
        corrections = [
            e for e in events
            if e.get("type") == "scoring" and e.get("user_correction")
        ]
        if len(corrections) >= 3:
            topics = [e.get("prompt_preview", "") for e in events if e.get("type") == "user_prompt"]
            hypotheses.append({
                "type": "recurring_problem",
                "content": f"Repeated corrections detected ({len(corrections)} in recent events). Topics: {'; '.join(topics[:3])}",
                "confidence": min(0.9, 0.3 + 0.1 * len(corrections)),
                "tags": ["corrections", "pattern"],
            })

        # Pattern 2: GRPO convergence stall
        for mode, grpo_data in observations["grpo_state"].items():
            if grpo_data["iteration"] > 10 and grpo_data["convergence_gap"] > 0.5:
                hypotheses.append({
                    "type": "convergence_stall",
                    "content": f"Mode {mode} has {grpo_data['iteration']} iterations but convergence gap is still {grpo_data['convergence_gap']:.3f}. Strategy may need restructuring.",
                    "confidence": 0.7,
                    "tags": ["grpo", "convergence", mode],
                })

        # Pattern 4: Weight collapse (any weight near floor)
        for mode, grpo_data in observations["grpo_state"].items():
            for weight_name, value in grpo_data["weights"].items():
                if value <= config.GRPO_WEIGHT_FLOOR * 1.5:
                    hypotheses.append({
                        "type": "weight_collapse",
                        "content": f"Mode {mode}: weight '{weight_name}' at {value:.3f} is near the floor ({config.GRPO_WEIGHT_FLOOR}). This category may be underpowered.",
                        "confidence": 0.65,
                        "tags": ["grpo", "weights", mode, weight_name],
                    })

        return hypotheses[:self.max_findings]

    # ------------------------------------------------------------------
    # Cross-project flow (Patterns 3, 5, 6, 7, 8)
    # ------------------------------------------------------------------

    def run_cross_project_cycle(
        self,
        project_states: dict[str, StateManager],
    ) -> dict[str, list[dict]]:
        """Run ONE cross-project research cycle.

        Walks `config.load_registry_validated()` exactly once total via
        `_observe_cross`. Returns hypotheses grouped by source pid via
        `_group_by_project`. WRITES NOTHING — caller fans out by calling
        `_integrate(hyps, target_state=project_states[source_pid])` per group.
        """
        observations = self._observe_cross(project_states)
        hypotheses = self._hypothesize_cross(observations)
        return self._group_by_project(hypotheses)

    def _observe_cross(
        self,
        project_states: dict[str, StateManager],
    ) -> dict:
        """Gather cross-project observations via a SINGLE registry walk.

        Returns `git_changes` (one entry per project with recent commits),
        `forgestream` (per-project), and `analyzed_files_per_project` (pid →
        set of files mentioned in that project's context library) so Pattern 3
        can compute coverage gaps without re-walking.
        """
        observations: dict = {
            "git_changes": [],
            "forgestream": {},
            "analyzed_files_per_project": {},
            "project_states": project_states,
        }

        try:
            registry = config.load_registry_validated()  # OT S2: validated paths only
        except Exception:
            return observations

        for project_path in registry:
            pid = config.project_id(project_path)

            # Build analyzed_files for this project from its context library, if we have a state for it
            if pid in project_states:
                analyzed: set[str] = set()
                state = project_states[pid]
                for mode in config.MODES:
                    try:
                        for entry in state.read_context_library(mode):
                            analyzed.update(_re.findall(r'[\w./]+\.\w{1,4}', entry.content))
                    except Exception:
                        continue
                observations["analyzed_files_per_project"][pid] = analyzed

            # git log for this project (the SINGLE registry walk pays here)
            try:
                result = subprocess.run(
                    ["git", "--no-pager", "log", "--since=4h", "--stat", "--format=%H|%s|%ct"],
                    cwd=project_path, capture_output=True, text=True, timeout=10,
                )
                if result.returncode == 0 and result.stdout.strip():
                    observations["git_changes"].append({
                        "project": project_path,
                        "pid": pid,
                        "log": result.stdout,
                    })
            except Exception:
                pass

            # ForgeStream observations (Pattern 5/6/7)
            project_fs: dict = {}

            # Read forgestream_meetings.jsonl from Sentinel state dir
            meetings_path = config.PROJECTS_DIR / pid / "forgestream_meetings.jsonl"
            if meetings_path.exists():
                meetings = []
                try:
                    for line in meetings_path.read_text().splitlines()[-50:]:
                        try:
                            meetings.append(_json.loads(line))
                        except (ValueError, _json.JSONDecodeError):
                            continue
                except Exception:
                    pass
                if meetings:
                    project_fs["meetings"] = meetings

            # Discover ForgeStream data dirs from project path
            try:
                data_dir = _Path(project_path) / "data"
                if data_dir.exists():
                    for candidate in [data_dir] + [d for d in data_dir.iterdir() if d.is_dir()]:
                        wh_path = candidate / "weights_history.json"
                        if wh_path.exists():
                            try:
                                history = _json.loads(wh_path.read_text())
                                if isinstance(history, list) and history:
                                    project_fs["weights_history"] = history[-20:]
                                    project_fs["data_dir"] = str(candidate)
                            except (ValueError, _json.JSONDecodeError):
                                continue

                            for fname in ("rapport_weights.json", "config_overrides.json", "prompt_params.json"):
                                fpath = candidate / fname
                                if fpath.exists():
                                    try:
                                        project_fs[fname.replace(".json", "")] = _json.loads(fpath.read_text())
                                    except (ValueError, _json.JSONDecodeError):
                                        continue
                            break  # use first data dir found
            except Exception:
                pass

            if project_fs:
                project_fs["pid"] = pid
                observations["forgestream"][project_path] = project_fs

        return observations

    def _hypothesize_cross(self, observations: dict) -> list[dict]:
        """Patterns 3, 5, 6, 7, 8 — cross-project. Each emission MUST set the
        canonical `project:<source_pid>` tag (spec §4 mandate).
        """
        hypotheses: list[dict] = []

        # Pattern 3: Uncovered code changes
        for change in observations.get("git_changes", []):
            log_text = change.get("log", "")
            source_pid = change.get("pid", "")
            if not source_pid:
                continue
            changed_files = _re.findall(r'^\s+(\S+)\s+\|', log_text, _re.MULTILINE)
            if not changed_files:
                continue
            analyzed_files = observations.get("analyzed_files_per_project", {}).get(source_pid, set())
            uncovered = [f for f in changed_files if not any(a in f or f in a for a in analyzed_files)]
            if uncovered:
                hypotheses.append({
                    "type": "uncovered_change",
                    "content": f"{len(uncovered)} files changed in {source_pid} (last 4h) but not analyzed: {', '.join(uncovered[:5])}",
                    "confidence": min(0.9, 0.5 + 0.05 * len(uncovered)),
                    "tags": [f"project:{source_pid}", "gap", "coverage"],
                })

        # ForgeStream patterns 5/6/7
        for project_path, fs_data in observations.get("forgestream", {}).items():
            source_pid = fs_data.get("pid") or config.project_id(project_path)

            # Pattern 5: ForgeStream convergence stall (weight flatline)
            weights_history = fs_data.get("weights_history", [])
            if len(weights_history) >= 5:
                recent_weights = [
                    h.get("weights", {})
                    for h in weights_history[-10:]
                    if isinstance(h, dict) and h.get("weights")
                ]
                if len(recent_weights) >= 5:
                    for wname in recent_weights[0]:
                        vals = [w.get(wname, 0) for w in recent_weights]
                        if len(vals) >= 5:
                            mean = sum(vals) / len(vals)
                            sd = (sum((v - mean) ** 2 for v in vals) / len(vals)) ** 0.5
                            if sd < config.DORMANCY_SD_THRESHOLD:
                                hypotheses.append({
                                    "type": "convergence_stall",
                                    "content": (
                                        f"ForgeStream {source_pid}: weight '{wname}' flatlined "
                                        f"(SD={sd:.4f} < {config.DORMANCY_SD_THRESHOLD}) over last "
                                        f"{len(vals)} meetings. GRPO may need sigma increase."
                                    ),
                                    "confidence": 0.75,
                                    "tags": [f"project:{source_pid}", "forgestream", "convergence", wname],
                                })

            # Pattern 6: ForgeStream weight collapse (near floor)
            if weights_history:
                latest = weights_history[-1]
                latest_weights = latest.get("weights", {}) if isinstance(latest, dict) else {}
                for wname, wval in latest_weights.items():
                    if isinstance(wval, (int, float)) and wval <= 0.075:  # 1.5x floor (0.05)
                        hypotheses.append({
                            "type": "weight_collapse",
                            "content": (
                                f"ForgeStream {source_pid}: evaluator weight '{wname}' at "
                                f"{wval:.3f} — near floor. This dimension may be undervalued."
                            ),
                            "confidence": 0.65,
                            "tags": [f"project:{source_pid}", "forgestream", "weights", wname],
                        })

            # Pattern 7: Recurring zero-claim meetings
            meetings = fs_data.get("meetings", [])
            if len(meetings) >= 3:
                claim_counts = [m.get("claim_count", 0) for m in meetings]
                zero_claim_meetings = sum(1 for c in claim_counts if c == 0)
                if zero_claim_meetings >= 3:
                    hypotheses.append({
                        "type": "recurring_problem",
                        "content": (
                            f"ForgeStream {source_pid}: {zero_claim_meetings}/{len(meetings)} "
                            f"meetings produced 0 claims. Extraction pipeline may be misconfigured."
                        ),
                        "confidence": 0.8,
                        "tags": [f"project:{source_pid}", "forgestream", "extraction"],
                    })

        # Pattern 8: Unresolved meeting topics (Novelty 3 — meeting prep)
        try:
            from meeting_prep import MeetingPrepEngine
            try:
                registry = config.load_registry_validated()
            except Exception:
                registry = []
            for project_path in registry:
                source_pid = config.project_id(project_path)
                proj_state_dir = config.PROJECTS_DIR / source_pid
                if not proj_state_dir.exists():
                    continue
                prep = MeetingPrepEngine(proj_state_dir)
                unresolved = prep.extract_unresolved_topics(n_meetings=5)
                if unresolved:
                    topics_preview = "; ".join(u["text"][:80] for u in unresolved[:3])
                    hypotheses.append({
                        "type": "meeting_prep",
                        "content": f"Unresolved topics from recent meetings ({len(unresolved)} total): {topics_preview}",
                        "confidence": 0.75,
                        "tags": [f"project:{source_pid}", "forgestream", "meeting_prep", "unresolved"],
                    })
        except Exception:
            pass

        return hypotheses[:self.max_findings * len(observations.get("project_states", {}) or [None])]

    def _group_by_project(self, hypotheses: list[dict]) -> dict[str, list[dict]]:
        """Group cross-project hypotheses by canonical project:<pid> tag.

        Per Appendix B of spec: cross-project hypotheses MUST carry exactly one
        project: tag whose suffix is the source pid. Hypotheses without a
        project: tag are dropped (logged WARN) — they belong to the per-project
        flow, not the cross-project flow.
        """
        grouped: dict[str, list[dict]] = {}
        for h in hypotheses:
            tags = h.get("tags", [])
            proj_tags = [t for t in tags if t.startswith("project:")]
            if len(proj_tags) != 1:
                logger.warning(
                    "cross-project hypothesis without canonical project tag: type=%s tags=%s",
                    h.get("type"), tags,
                )
                continue
            pid = proj_tags[0][len("project:"):]
            grouped.setdefault(pid, []).append(h)
        return grouped

    # ------------------------------------------------------------------
    # _integrate (with target_state fan-out)
    # ------------------------------------------------------------------

    def _integrate(
        self,
        hypotheses: list[dict],
        target_state: Optional[StateManager] = None,
    ) -> list[dict]:
        """Store validated findings in the insight_miner's context library.

        Per Appendix C of spec:
        - target = target_state if provided else self.state
        - Tautology filter applies first (preserved verbatim).
        - Dedup against TARGET library (R4 fix), not self.state.
        - When target_state is provided, every hypothesis's project: tag must
          match target's pid (R2 invariant); skip + log on mismatch.
        - When no project: tag is set, fall back to caller's pid (preserves
          the prior R5 behavior for per-project flow).
        """
        target: StateManager = target_state if target_state is not None else self.state

        # Tautology filter
        pre_filter_count = len(hypotheses)
        hypotheses_filtered: list[dict] = []
        for h in hypotheses:
            matched = [p for p in _TAUTOLOGY_PATTERNS if _re.search(p, h["content"])]
            if matched:
                logger.debug("Tautology filter rejected: %r (matched: %s)", h["content"][:80], matched[0])
            else:
                hypotheses_filtered.append(h)
        hypotheses = hypotheses_filtered
        if pre_filter_count > len(hypotheses):
            logger.info("Tautology filter: rejected %d/%d hypotheses",
                        pre_filter_count - len(hypotheses), pre_filter_count)

        # R4 fix: dedup against TARGET library, not caller's
        existing = target.read_context_library("insight_miner")
        existing_texts = {e.content for e in existing}
        hypotheses = [h for h in hypotheses if not any(_word_overlap(h["content"], ex) > 0.8 for ex in existing_texts)]

        # Resolve target pid for the R2 invariant check via state_dir.name
        target_pid: Optional[str] = None
        if target_state is not None:
            target_pid = _pid_from_state(target)

        findings: list[dict] = []
        for hyp in hypotheses:
            hyp_tags = list(hyp.get("tags", []))

            # R5 preservation: only fill caller-pid when no project: tag exists
            if not any(t.startswith("project:") for t in hyp_tags):
                caller_pid = _pid_from_state(self.state) or ""
                if caller_pid:
                    hyp_tags.append(f"project:{caller_pid}")

            # R2 invariant: when target_state is provided, the canonical project: tag
            # must match target's pid. Skip + log on mismatch.
            if target_state is not None and target_pid:
                proj_tags = [t for t in hyp_tags if t.startswith("project:")]
                if not any(t == f"project:{target_pid}" for t in proj_tags):
                    logger.warning(
                        "skipping hypothesis: canonical project tag %r does not match target %r",
                        proj_tags, target_pid,
                    )
                    continue

            entry = ContextEntry(
                entry_type="research_finding",
                mode="insight_miner",
                content=hyp["content"],
                confidence=hyp["confidence"],
                tags=hyp_tags,
                source_session=f"autoresearch-cycle-{self.cycle_count}",
            )
            target.append_context_library("insight_miner", entry)
            findings.append({
                "entry_id": entry.entry_id,
                "type": hyp["type"],
                "content": hyp["content"],
                "confidence": hyp["confidence"],
            })

        return findings
