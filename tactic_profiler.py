"""Tactic Profiler -- tracks reasoning pattern proficiency across sessions and domains.

Tactic identification via Jaccard similarity against known patterns.
Proficiency tracking via EMA (alpha=0.1) — same contraction mapping as Q-values.
Gap analysis identifies low-proficiency and transfer candidates.

Section 4 of SPEC_THINKING_BLOCK_COMPILER.md
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from uuid import uuid4

from pydantic import BaseModel, Field

import config

logger = logging.getLogger("sentinel.tactic_profiler")


# --- Data Models ---

class Tactic(BaseModel):
    """An abstract reasoning pattern that generalizes across instances."""
    tactic_id: str = Field(default_factory=lambda: str(uuid4())[:12])
    pattern_description: str = ""
    domain: str = "general"
    exemplars: list[str] = Field(default_factory=list)
    proficiency_score: float = 0.5
    deployment_count: int = 0
    last_deployed: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    failure_modes: list[str] = Field(default_factory=list)
    related_tactics: list[str] = Field(default_factory=list)


class TacticProfile(BaseModel):
    """Aggregate tactic profile for a domain."""
    domain: str = ""
    tactics: dict[str, Tactic] = Field(default_factory=dict)
    total_deployments: int = 0
    mean_proficiency: float = 0.5


class TacticGap(BaseModel):
    """A training gap detected by the profiler."""
    tactic_id: str = ""
    domain: str = ""
    gap_type: str = ""  # "low_proficiency" | "zero_deployment" | "transfer_candidate"
    proficiency_score: float = 0.0
    deployment_count: int = 0
    morphism_source: str = ""


# --- Jaccard Similarity ---

def _jaccard_word_similarity(a: str, b: str) -> float:
    """Word-level Jaccard similarity between two strings."""
    words_a = set(w.lower() for w in a.split() if len(w) > 2)
    words_b = set(w.lower() for w in b.split() if len(w) > 2)
    if not words_a or not words_b:
        return 0.0
    intersection = words_a & words_b
    union = words_a | words_b
    return len(intersection) / len(union)


# --- Tactic Profiler ---

class TacticProfiler:
    """Tracks tactic proficiency across sessions and domains."""

    def __init__(self, state_dir: Path):
        self._state_dir = state_dir
        self._tactics_path = state_dir / "tactics.json"
        self._log_path = state_dir / "tactic_log.jsonl"
        self._tactics: dict[str, dict[str, Tactic]] = {}  # domain -> {tactic_id -> Tactic}
        self._load()

    def _load(self) -> None:
        if self._tactics_path.exists():
            try:
                data = json.loads(self._tactics_path.read_text())
                for domain, tactics_data in data.items():
                    self._tactics[domain] = {}
                    for tid, tdata in tactics_data.items():
                        self._tactics[domain][tid] = Tactic.model_validate(tdata)
            except (json.JSONDecodeError, Exception):
                pass

    def _save(self) -> None:
        self._tactics_path.parent.mkdir(parents=True, exist_ok=True)
        data = {}
        for domain, tactics in self._tactics.items():
            data[domain] = {tid: t.model_dump(mode="json") for tid, t in tactics.items()}
        tmp = self._tactics_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, default=str))
        tmp.rename(self._tactics_path)

    def register_deployment(self, tactic_pattern: str, domain: str,
                            block_id: str = "") -> str:
        """Register a tactic deployment. Returns tactic_id (existing or new)."""
        threshold = getattr(config, "TACTIC_MATCH_THRESHOLD", 0.3)
        max_exemplars = getattr(config, "TACTIC_MAX_EXEMPLARS", 20)

        domain_tactics = self._tactics.setdefault(domain, {})

        # Find best matching existing tactic
        best_match_id = ""
        best_similarity = 0.0
        for tid, tactic in domain_tactics.items():
            sim = _jaccard_word_similarity(tactic_pattern, tactic.pattern_description)
            if sim > best_similarity:
                best_similarity = sim
                best_match_id = tid

        if best_similarity >= threshold and best_match_id:
            # Match to existing tactic
            tactic = domain_tactics[best_match_id]
            tactic.deployment_count += 1
            tactic.last_deployed = datetime.now(timezone.utc)
            if block_id and len(tactic.exemplars) < max_exemplars:
                tactic.exemplars.append(block_id)
            self._save()
            self._log_deployment(best_match_id, domain, block_id, matched=True)
            return best_match_id
        else:
            # Create new tactic
            tactic = Tactic(
                pattern_description=tactic_pattern[:500],
                domain=domain,
                exemplars=[block_id] if block_id else [],
                deployment_count=1,
            )
            domain_tactics[tactic.tactic_id] = tactic
            self._save()
            self._log_deployment(tactic.tactic_id, domain, block_id, matched=False)
            return tactic.tactic_id

    def update_proficiency(self, tactic_id: str, outcome: bool,
                           alpha: float = 0.1) -> float:
        """Update proficiency score with EMA."""
        for domain_tactics in self._tactics.values():
            if tactic_id in domain_tactics:
                tactic = domain_tactics[tactic_id]
                reward = 1.0 if outcome else 0.0
                tactic.proficiency_score += alpha * (reward - tactic.proficiency_score)
                tactic.proficiency_score = max(0.0, min(1.0, tactic.proficiency_score))
                if not outcome:
                    tactic.failure_modes.append(f"failure at deployment {tactic.deployment_count}")
                    tactic.failure_modes = tactic.failure_modes[-10:]  # Keep last 10
                self._save()
                return tactic.proficiency_score
        return 0.5  # Not found

    def detect_gaps(self, domain: str) -> list[TacticGap]:
        """Identify training gaps in a domain."""
        low_prof_threshold = getattr(config, "TACTIC_LOW_PROFICIENCY", 0.4)
        converged_threshold = getattr(config, "TACTIC_CONVERGED", 0.8)

        gaps: list[TacticGap] = []
        domain_tactics = self._tactics.get(domain, {})

        for tid, tactic in domain_tactics.items():
            # Low proficiency: deployed enough but still struggling
            if tactic.deployment_count >= 5 and tactic.proficiency_score < low_prof_threshold:
                gaps.append(TacticGap(
                    tactic_id=tid,
                    domain=domain,
                    gap_type="low_proficiency",
                    proficiency_score=tactic.proficiency_score,
                    deployment_count=tactic.deployment_count,
                ))

        # Check for transfer candidates from other domains
        for other_domain, other_tactics in self._tactics.items():
            if other_domain == domain:
                continue
            for other_tid, other_tactic in other_tactics.items():
                if other_tactic.proficiency_score >= converged_threshold:
                    # Check if similar tactic exists in target domain
                    has_equivalent = False
                    for tid, tactic in domain_tactics.items():
                        sim = _jaccard_word_similarity(
                            other_tactic.pattern_description,
                            tactic.pattern_description,
                        )
                        if sim >= 0.3:
                            has_equivalent = True
                            if tactic.deployment_count == 0:
                                gaps.append(TacticGap(
                                    tactic_id=tid,
                                    domain=domain,
                                    gap_type="zero_deployment",
                                    proficiency_score=tactic.proficiency_score,
                                    deployment_count=0,
                                    morphism_source=other_tid,
                                ))
                            break
                    if not has_equivalent:
                        gaps.append(TacticGap(
                            tactic_id=other_tid,
                            domain=domain,
                            gap_type="transfer_candidate",
                            proficiency_score=other_tactic.proficiency_score,
                            deployment_count=0,
                            morphism_source=other_tid,
                        ))

        # Sort: transfer_candidate > low_proficiency > zero_deployment
        priority = {"transfer_candidate": 0, "low_proficiency": 1, "zero_deployment": 2}
        gaps.sort(key=lambda g: priority.get(g.gap_type, 3))
        return gaps

    def get_profile(self, domain: str) -> TacticProfile:
        """Get aggregate profile for a domain."""
        domain_tactics = self._tactics.get(domain, {})
        total_deployments = sum(t.deployment_count for t in domain_tactics.values())
        profs = [t.proficiency_score for t in domain_tactics.values()]
        mean_prof = sum(profs) / max(len(profs), 1)

        return TacticProfile(
            domain=domain,
            tactics=domain_tactics,
            total_deployments=total_deployments,
            mean_proficiency=mean_prof,
        )

    def get_all_domains(self) -> list[str]:
        return list(self._tactics.keys())

    def get_tactic(self, tactic_id: str) -> Optional[Tactic]:
        for domain_tactics in self._tactics.values():
            if tactic_id in domain_tactics:
                return domain_tactics[tactic_id]
        return None

    def _log_deployment(self, tactic_id: str, domain: str,
                        block_id: str, matched: bool) -> None:
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        with self._log_path.open("a") as f:
            f.write(json.dumps({
                "tactic_id": tactic_id,
                "domain": domain,
                "block_id": block_id,
                "matched": matched,
                "ts": datetime.now(timezone.utc).isoformat(),
            }) + "\n")
