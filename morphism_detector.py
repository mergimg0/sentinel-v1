"""Morphism Detector -- cross-domain reasoning isomorphism detection + validation.

Identifies cross-domain reasoning isomorphisms by:
1. Structural similarity of segment patterns across domain pairs
2. Empirical validation via 5-exemplar cross-application
3. Convergence inheritance via SOS Theorem 3.15

Batch operation: runs every 30 minutes (GRPO-tunable: 10-120 min).
Not on the hot path.

Section 5 of SPEC_THINKING_BLOCK_COMPILER.md
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from uuid import uuid4

from pydantic import BaseModel, Field

import config

logger = logging.getLogger("sentinel.morphism_detector")


# --- Data Models ---

class Morphism(BaseModel):
    """An SOS morphism between tactics in different domains."""
    morphism_id: str = Field(default_factory=lambda: str(uuid4())[:12])
    source_tactic_id: str = ""
    target_tactic_id: str = ""
    source_domain: str = ""
    target_domain: str = ""
    mapping: dict[str, str] = Field(default_factory=dict)
    structural_similarity: float = 0.0
    confidence: float = 0.0
    empirical_transfer_score: float = 0.0
    sos_convergence_inherited: bool = False
    validated: bool = False
    validation_exemplars: int = 0
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class MorphismGraph(BaseModel):
    """Graph of cross-domain morphisms."""
    morphisms: dict[str, Morphism] = Field(default_factory=dict)
    domain_clusters: dict[str, list[str]] = Field(default_factory=dict)
    transfer_candidates: list[tuple[str, str]] = Field(default_factory=list)


# --- Structural Similarity ---

def _segment_pattern_signature(exemplar_blocks: list[dict]) -> list[str]:
    """Extract average segment type sequence from exemplar blocks.

    Returns the most common segment type sequence across exemplars.
    """
    if not exemplar_blocks:
        return []

    sequences = []
    for block in exemplar_blocks:
        segments = block.get("segments", [])
        seq = []
        for seg in segments:
            st = seg.get("segment_type", "opaque")
            if isinstance(st, str):
                seq.append(st)
        if seq:
            sequences.append(tuple(seq))

    if not sequences:
        return []

    # Return the most common sequence (or the longest if all different)
    counter = Counter(sequences)
    most_common = counter.most_common(1)[0][0]
    return list(most_common)


def compute_structural_similarity(
    source_exemplars: list[dict],
    target_exemplars: list[dict],
) -> float:
    """Compute structural similarity between two tactics' exemplar blocks.

    Compares:
    1. Segment type sequence pattern (Jaccard on type sets) — weight 0.5
    2. Entity type overlap — weight 0.3
    3. Output type match — weight 0.2
    """
    source_sig = _segment_pattern_signature(source_exemplars)
    target_sig = _segment_pattern_signature(target_exemplars)

    if not source_sig or not target_sig:
        return 0.0

    # 1. Segment type sequence similarity
    source_types = set(source_sig)
    target_types = set(target_sig)
    if source_types or target_types:
        type_jaccard = len(source_types & target_types) / len(source_types | target_types)
    else:
        type_jaccard = 0.0

    # 2. Entity overlap
    source_entities = set()
    target_entities = set()
    for block in source_exemplars:
        for seg in block.get("segments", []):
            for e in seg.get("extracted_entities", []):
                source_entities.add(type(e).__name__ if not isinstance(e, str) else "str")
    for block in target_exemplars:
        for seg in block.get("segments", []):
            for e in seg.get("extracted_entities", []):
                target_entities.add(type(e).__name__ if not isinstance(e, str) else "str")

    entity_overlap = 0.0
    if source_entities or target_entities:
        entity_overlap = len(source_entities & target_entities) / max(len(source_entities | target_entities), 1)

    # 3. Output type match (both have same terminal segment types?)
    source_terminal = source_sig[-1] if source_sig else ""
    target_terminal = target_sig[-1] if target_sig else ""
    output_match = 1.0 if source_terminal == target_terminal else 0.0

    similarity = 0.5 * type_jaccard + 0.3 * entity_overlap + 0.2 * output_match
    return similarity


# --- Morphism Detector ---

class MorphismDetector:
    """Identifies cross-domain reasoning isomorphisms."""

    def __init__(self, state_dir: Path):
        self._state_dir = state_dir
        self._graph_path = state_dir / "morphism_graph.json"
        self._graph = MorphismGraph()
        self._load()

    def _load(self) -> None:
        if self._graph_path.exists():
            try:
                data = json.loads(self._graph_path.read_text())
                morphisms = {}
                for mid, mdata in data.get("morphisms", {}).items():
                    morphisms[mid] = Morphism.model_validate(mdata)
                self._graph = MorphismGraph(
                    morphisms=morphisms,
                    domain_clusters=data.get("domain_clusters", {}),
                    transfer_candidates=[tuple(t) for t in data.get("transfer_candidates", [])],
                )
            except (json.JSONDecodeError, Exception):
                pass

    def _save(self) -> None:
        self._graph_path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "morphisms": {mid: m.model_dump(mode="json") for mid, m in self._graph.morphisms.items()},
            "domain_clusters": self._graph.domain_clusters,
            "transfer_candidates": self._graph.transfer_candidates,
        }
        tmp = self._graph_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, default=str))
        tmp.rename(self._graph_path)

    def detect_candidates(
        self,
        tactics_by_domain: dict[str, dict[str, dict]],
    ) -> list[Morphism]:
        """Scan all tactic pairs across domains for structural similarity.

        Args:
            tactics_by_domain: {domain: {tactic_id: {pattern_description, exemplars, ...}}}

        Returns: unvalidated morphism candidates with structural_similarity >= threshold.
        """
        threshold = getattr(config, "MORPHISM_STRUCTURAL_THRESHOLD", 0.6)
        candidates = []
        domains = list(tactics_by_domain.keys())

        for i, domain_a in enumerate(domains):
            for domain_b in domains[i + 1:]:
                for tid_a, tactic_a in tactics_by_domain[domain_a].items():
                    for tid_b, tactic_b in tactics_by_domain[domain_b].items():
                        # Check if morphism already exists
                        existing = any(
                            m.source_tactic_id == tid_a and m.target_tactic_id == tid_b
                            for m in self._graph.morphisms.values()
                        )
                        if existing:
                            continue

                        exemplars_a = tactic_a.get("exemplar_blocks", [])
                        exemplars_b = tactic_b.get("exemplar_blocks", [])

                        similarity = compute_structural_similarity(exemplars_a, exemplars_b)
                        if similarity >= threshold:
                            morphism = Morphism(
                                source_tactic_id=tid_a,
                                target_tactic_id=tid_b,
                                source_domain=domain_a,
                                target_domain=domain_b,
                                structural_similarity=similarity,
                            )
                            candidates.append(morphism)
                            self._graph.morphisms[morphism.morphism_id] = morphism

        if candidates:
            self._save()
            logger.info("Morphism detection found %d candidates", len(candidates))

        return candidates

    def validate_morphism(
        self,
        morphism_id: str,
        source_exemplar_results: list[bool],
    ) -> bool:
        """Empirically validate a morphism candidate.

        Args:
            morphism_id: ID of the morphism to validate
            source_exemplar_results: For each exemplar, did the translated reasoning
                                     produce correct results in the target domain?

        Returns: True if validated (3+ of exemplars passed).
        """
        morphism = self._graph.morphisms.get(morphism_id)
        if not morphism:
            return False

        n_required = getattr(config, "MORPHISM_VALIDATION_EXEMPLARS", 5)
        correct_count = sum(1 for r in source_exemplar_results if r)

        morphism.validation_exemplars = len(source_exemplar_results)
        morphism.empirical_transfer_score = correct_count / max(len(source_exemplar_results), 1)

        # 3+ of 5 (or proportional) must pass
        required_pass = max(3, int(n_required * 0.6))
        if correct_count >= required_pass:
            morphism.validated = True
            morphism.confidence = morphism.empirical_transfer_score
            logger.info("Morphism %s validated: %d/%d correct",
                        morphism_id, correct_count, len(source_exemplar_results))
        else:
            morphism.validated = False
            morphism.confidence = morphism.empirical_transfer_score * 0.5

        self._save()
        return morphism.validated

    def check_convergence_inheritance(
        self,
        morphism_id: str,
        source_proficiency: float,
    ) -> bool:
        """Check if convergence should be inherited via SOS Theorem 3.15.

        Requires: source_proficiency >= 0.8 AND morphism.validated = True.
        """
        converged_threshold = getattr(config, "TACTIC_CONVERGED", 0.8)
        morphism = self._graph.morphisms.get(morphism_id)
        if not morphism or not morphism.validated:
            return False

        if source_proficiency >= converged_threshold:
            morphism.sos_convergence_inherited = True
            self._save()
            logger.info("Morphism %s inherits convergence (source proficiency=%.2f)",
                        morphism_id, source_proficiency)
            return True

        return False

    def find_transfer_candidates(
        self,
        tactics_by_domain: dict[str, dict[str, dict]],
    ) -> list[tuple[str, str]]:
        """Find (source_tactic_id, target_domain) pairs where convergence transfers."""
        converged_threshold = getattr(config, "TACTIC_CONVERGED", 0.8)
        candidates = []

        for morphism in self._graph.morphisms.values():
            if not morphism.validated or not morphism.sos_convergence_inherited:
                continue

            # Check source proficiency
            source_domain_tactics = tactics_by_domain.get(morphism.source_domain, {})
            source = source_domain_tactics.get(morphism.source_tactic_id, {})
            source_prof = source.get("proficiency_score", 0.0)

            if source_prof < converged_threshold:
                continue

            # Check target has room for improvement
            target_domain_tactics = tactics_by_domain.get(morphism.target_domain, {})
            target = target_domain_tactics.get(morphism.target_tactic_id, {})
            target_prof = target.get("proficiency_score", 1.0)

            if target_prof < 0.5:
                candidates.append((morphism.source_tactic_id, morphism.target_domain))

        self._graph.transfer_candidates = candidates
        self._save()
        return candidates

    def get_graph(self) -> MorphismGraph:
        return self._graph

    def stats(self) -> dict:
        total = len(self._graph.morphisms)
        validated = sum(1 for m in self._graph.morphisms.values() if m.validated)
        inherited = sum(1 for m in self._graph.morphisms.values() if m.sos_convergence_inherited)
        return {
            "total_morphisms": total,
            "validated": validated,
            "convergence_inherited": inherited,
            "transfer_candidates": len(self._graph.transfer_candidates),
        }
