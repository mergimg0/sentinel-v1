"""Coordination DAG for research workloads.

Routes research findings through a 5-phase pipeline tuned for
gap->protocol->search->synthesis->challenge->integrate workflows.

Unlike the code DAG (coordination_dag.py), this variant:
  - Removes sandbox pre-simulation (no code to simulate)
  - Replaces PF spec-writing with search protocol design
  - Replaces OT code review with claim contradiction detection
  - Adds AS corpus graph integration as final phase
  - Uses research-specific GRPO weight categories
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone

import config
from models import Insight
from state import StateManager

logger = logging.getLogger("sentinel.research_dag")

# Research routing thresholds
RESEARCH_DIRECT_THRESHOLD = 1      # Single-source gap fill
RESEARCH_FULL_DAG_THRESHOLD = 3    # Multi-domain cross-cutting gap


class ResearchCoordinationDAG:
    """Routes research findings through the optimal mode pipeline."""

    def __init__(self, state_manager: StateManager):
        self.state = state_manager
        self.dag_log_path = state_manager.state_dir / "research_dag_executions.jsonl"

    def route(self, finding: dict) -> str:
        """Research complexity router. Returns DIRECT, LIGHTWEIGHT, or FULL_DAG.

        DIRECT: Single-source gap fill (1 domain, <3 search queries)
        LIGHTWEIGHT: Standard gap investigation (1-2 domains)
        FULL_DAG: Cross-cutting research (3+ domains, contradictions, or
                  findings that challenge existing corpus claims)
        """
        domains = finding.get("research_domains", [])
        contradictions = finding.get("contradictions_detected", 0)
        search_queries = len(finding.get("search_queries", []))
        priority = finding.get("priority", "P2")
        challenges_existing = finding.get("challenges_existing_claims", False)

        if len(domains) <= 1 and search_queries <= 3 and not challenges_existing:
            route = "DIRECT"
        elif (len(domains) >= RESEARCH_FULL_DAG_THRESHOLD
              or contradictions > 0
              or challenges_existing
              or priority == "P0"):
            route = "FULL_DAG"
        else:
            route = "LIGHTWEIGHT"

        self._log_dag_event("research_dag_route", {
            "finding_id": finding.get("id", "unknown"),
            "route": route,
            "domains": domains,
            "contradictions": contradictions,
            "priority": priority,
        })
        return route

    def plan_full_dag(self, finding: dict) -> list[dict]:
        """Plan a FULL_DAG research execution.

        Phase 1: Gap Identification    -- IR analyzes corpus, identifies specific questions
        Phase 2: Search Protocol       -- PF writes PRISMA-style search protocol
        Phase 3: Evidence Synthesis    -- IM executes searches, extracts findings
        Phase 4: Contradiction Detection -- OT adversarially challenges claims
        Phase 5: Corpus Integration    -- AS maps findings into knowledge graph
        """
        finding_id = finding.get("id", "unknown")
        gap_title = finding.get("title", "")
        corpus_context = finding.get("corpus_context", "")

        # Clean corpus context — strip raw hook JSON before injection
        clean_context = re.sub(r'\{[^{}]*"type"\s*:\s*"system"[^{}]*\}', '', corpus_context)
        clean_context = clean_context.strip()[:400]

        phases = [
            {
                "phase": 1,
                "name": "gap_identification",
                "targets": ["idea_reactor"],
                "parallel": False,
                "description": "IR identifies specific knowledge gaps and research questions",
                "inject_template": (
                    f"[SENTINEL:DAG:RESEARCH] GAP ANALYSIS for {finding_id}: "
                    f"Analyze the existing corpus for knowledge gap '{gap_title}'. "
                    f"Identify: (a) what is already known, (b) what specific questions remain, "
                    f"(c) what adjacent research areas could provide confirming/disconfirming evidence. "
                    f"Corpus context: {clean_context}"
                ),
            },
            {
                "phase": 2,
                "name": "search_protocol",
                "targets": ["prompt_forge"],
                "parallel": False,
                "description": "PF writes PRISMA-style systematic search protocol",
                "inject_template": (
                    f"[SENTINEL:DAG:RESEARCH] SEARCH PROTOCOL for {finding_id}: "
                    f"Write a systematic review protocol for gap '{gap_title}'. "
                    f"Include: (a) search databases (PubMed, Scopus, preprint servers), "
                    f"(b) search query syntax with boolean operators, "
                    f"(c) inclusion/exclusion criteria with dates and study types, "
                    f"(d) data extraction template (what fields to capture per source), "
                    f"(e) quality assessment checklist for each source type."
                ),
            },
            {
                "phase": 3,
                "name": "evidence_synthesis",
                "targets": ["insight_miner"],
                "parallel": False,
                "description": "IM executes searches and synthesizes evidence",
                "inject_template": (
                    f"[SENTINEL:DAG:RESEARCH] EVIDENCE SYNTHESIS for {finding_id}: "
                    f"Execute the search protocol for '{gap_title}'. "
                    f"For each source found: extract key claims, evidence strength, "
                    f"methodology quality, and relevance to the orexin-ADHD thesis. "
                    f"Map cross-references between new findings and existing corpus. "
                    f"Output structured evidence table with confidence ratings."
                ),
            },
            {
                "phase": 4,
                "name": "contradiction_detection",
                "targets": ["orange_team"],
                "parallel": False,
                "description": "OT adversarially challenges synthesized claims",
                "inject_template": (
                    f"[SENTINEL:DAG:RESEARCH] ADVERSARIAL REVIEW for {finding_id}: "
                    f"Challenge the synthesized evidence for '{gap_title}'. "
                    f"Find: (a) the strongest counter-argument to each major claim, "
                    f"(b) the weakest evidence link in the chain, "
                    f"(c) null results or negative findings that were overlooked, "
                    f"(d) methodological weaknesses in cited studies, "
                    f"(e) single-point-of-failure citations (claims resting on one source)."
                ),
            },
            {
                "phase": 5,
                "name": "corpus_integration",
                "targets": ["arch_sentinel"],
                "parallel": False,
                "description": "AS maps findings into existing corpus graph",
                "inject_template": (
                    f"[SENTINEL:DAG:RESEARCH] CORPUS INTEGRATION for {finding_id}: "
                    f"Map how findings for '{gap_title}' integrate into the existing knowledge graph. "
                    f"Identify: (a) which existing documents are extended by new evidence, "
                    f"(b) citation dependency graph and single-point-of-failure citations, "
                    f"(c) cross-reference density changes, "
                    f"(d) remaining gaps after integration."
                ),
            },
        ]

        self._log_dag_event("research_dag_planned", {
            "finding_id": finding_id,
            "phases": len(phases),
            "targets": [t for p in phases for t in p["targets"]],
        })
        return phases

    def execute_phase(self, phase: dict, finding_id: str) -> dict:
        """Execute a single research DAG phase by queuing injections."""
        results = []
        template = phase.get("inject_template", "")

        for target in phase["targets"]:
            if template:
                insight = Insight(
                    insight_id=f"rdag-{finding_id}-phase{phase['phase']}-{target}",
                    mode=target,
                    injectable_text=template,
                    confidence=0.85,
                    status="approved",
                )
                self.state.queue_injection(insight)
                results.append({"target": target, "injected": True})

        self._log_dag_event("research_dag_phase_executed", {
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

    def compute_dag_reward(self, execution: dict) -> dict:
        """Compute reward for research DAG execution.

        Research-specific metrics:
        - evidence_density: sources cited per 1000 words
        - cross_reference_count: links to existing corpus
        - contradiction_coverage: fraction of claims with adversarial review
        - gap_completion: did the gap get filled (binary)
        """
        planned = execution.get("planned_phases", 5)
        completed = execution.get("completed_phases", 0)
        evidence_density = execution.get("evidence_density", 0.0)
        cross_refs = execution.get("cross_reference_count", 0)
        contradictions_checked = execution.get("contradictions_checked", 0)
        gap_filled = execution.get("gap_filled", False)

        completion_rate = completed / max(planned, 1)
        evidence_bonus = min(0.2, evidence_density / 25.0)
        xref_bonus = min(0.15, cross_refs * 0.05)
        adversarial_bonus = 0.1 if contradictions_checked > 0 else 0.0
        gap_bonus = 0.3 if gap_filled else 0.0

        reward = max(0.0, min(1.0,
            completion_rate * 0.25 + evidence_bonus + xref_bonus +
            adversarial_bonus + gap_bonus
        ))

        result = {
            "reward": round(reward, 4),
            "completion_rate": round(completion_rate, 4),
            "evidence_bonus": round(evidence_bonus, 4),
            "xref_bonus": round(xref_bonus, 4),
            "adversarial_bonus": round(adversarial_bonus, 4),
            "gap_bonus": round(gap_bonus, 4),
        }
        self._log_dag_event("research_dag_reward", result)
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
        """Read recent research DAG execution events."""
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
