"""Phase-Aware GRPO Optimizer -- entropy-based cognitive phase classification.

4 phases: CONFUSION -> RECOGNITION -> SYNTHESIS -> SATURATION
Classification uses Shannon entropy over segment type distribution.

Phase modulations multiply GRPO scores by [0.6, 1.4], bounded by
existing GRPO_BLEND_RATIO=0.3.

Integration: grpo.py:_heuristic_score() after raw_score computation.

Section 6 of SPEC_THINKING_BLOCK_COMPILER.md
"""

from __future__ import annotations

import logging
import math
from enum import Enum
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

logger = logging.getLogger("sentinel.phase_classifier")


class CognitivePhase(str, Enum):
    CONFUSION = "confusion"
    RECOGNITION = "recognition"
    SYNTHESIS = "synthesis"
    SATURATION = "saturation"


class PhaseClassification(BaseModel):
    """Classification of a session's current cognitive phase."""
    phase: CognitivePhase = CognitivePhase.RECOGNITION
    confidence: float = 0.0
    entropy: float = 0.0
    transition_from: Optional[CognitivePhase] = None
    segment_counts: dict[str, int] = Field(default_factory=dict)


# Phase-conditional mode weight modulations
PHASE_MODULATIONS: dict[CognitivePhase, dict[str, float]] = {
    CognitivePhase.CONFUSION: {
        "arch_sentinel": 1.3,
        "token_economist": 1.0,
        "orange_team": 0.8,
        "idea_reactor": 0.7,
        "insight_miner": 1.1,
        "prompt_forge": 1.0,
    },
    CognitivePhase.RECOGNITION: {
        "arch_sentinel": 1.0,
        "token_economist": 1.3,
        "orange_team": 0.9,
        "idea_reactor": 0.9,
        "insight_miner": 1.1,
        "prompt_forge": 1.1,
    },
    CognitivePhase.SYNTHESIS: {
        "arch_sentinel": 0.8,
        "token_economist": 0.8,
        "orange_team": 0.6,
        "idea_reactor": 1.4,
        "insight_miner": 1.2,
        "prompt_forge": 1.0,
    },
    CognitivePhase.SATURATION: {
        "arch_sentinel": 1.0,
        "token_economist": 1.0,
        "orange_team": 1.4,
        "idea_reactor": 1.2,
        "insight_miner": 0.9,
        "prompt_forge": 1.0,
    },
}

# Number of segment types for entropy normalization
NUM_SEGMENT_TYPES = 7  # Excluding OPAQUE


class PhaseClassifier:
    """Classifies cognitive phase from segment type distribution."""

    def __init__(self):
        self._recent_compilations: list = []
        self._last_phase: Optional[CognitivePhase] = None
        self._known_cross_refs: set[tuple[str, str]] = set()

    def classify(self, compilation) -> PhaseClassification:
        """Classify cognitive phase from compilation result.

        Uses a sliding window of the last 5 compilations for trend detection.
        """
        self._recent_compilations.append(compilation)
        if len(self._recent_compilations) > 5:
            self._recent_compilations = self._recent_compilations[-5:]

        # Compute segment type distribution
        counts: dict[str, int] = {}
        for seg in compilation.segments:
            st = seg.segment_type if isinstance(seg.segment_type, str) else seg.segment_type.value
            counts[st] = counts.get(st, 0) + 1

        total = max(1, sum(counts.values()))
        probs = {k: v / total for k, v in counts.items()}

        # Shannon entropy
        entropy = -sum(p * math.log2(p) for p in probs.values() if p > 0)
        max_entropy = math.log2(NUM_SEGMENT_TYPES)
        normalized_entropy = entropy / max_entropy if max_entropy > 0 else 0

        # Ratios
        uncertainty_ratio = counts.get("uncertainty", 0) / total
        self_correction_ratio = counts.get("self_correction", 0) / total
        cross_ref_count = counts.get("cross_reference", 0)
        tactic_count = counts.get("tactic_deployment", 0)
        decision_count = counts.get("decision", 0)

        # Novelty check for cross-references
        novel_refs = 0
        if hasattr(compilation, "cross_references"):
            for cr in compilation.cross_references:
                src = getattr(cr, "source_concept", "")[:50]
                tgt = getattr(cr, "target_concept", "")[:50]
                key = (src, tgt)
                if key not in self._known_cross_refs:
                    novel_refs += 1
                    self._known_cross_refs.add(key)

        # Phase classification (entropy-based rules from spec)
        if normalized_entropy > 0.7 and (uncertainty_ratio > 0.25 or self_correction_ratio > 0.15):
            phase = CognitivePhase.CONFUSION
            confidence = min(0.95, 0.7 + normalized_entropy * 0.3)
        elif normalized_entropy <= 0.3 and novel_refs == 0 and tactic_count > 0:
            phase = CognitivePhase.SATURATION
            confidence = 0.80
        elif normalized_entropy <= 0.4 and novel_refs > 0 and decision_count > 0:
            phase = CognitivePhase.SYNTHESIS
            confidence = 0.85
        elif 0.3 < normalized_entropy <= 0.7:
            phase = CognitivePhase.RECOGNITION
            confidence = 0.75
        else:
            phase = CognitivePhase.CONFUSION if normalized_entropy > 0.5 else CognitivePhase.RECOGNITION
            confidence = 0.60

        transition = self._last_phase if self._last_phase != phase else None
        self._last_phase = phase

        return PhaseClassification(
            phase=phase,
            confidence=confidence,
            entropy=normalized_entropy,
            transition_from=transition,
            segment_counts=counts,
        )

    def get_current_phase(self) -> Optional[CognitivePhase]:
        return self._last_phase


# --- Module-level API ---

_classifiers: dict[str, PhaseClassifier] = {}


def get_classifier(state_dir: Path) -> PhaseClassifier:
    key = str(state_dir)
    if key not in _classifiers:
        _classifiers[key] = PhaseClassifier()
    return _classifiers[key]


def get_phase(state_dir: Path) -> Optional[PhaseClassification]:
    """Get the current phase classification for a project."""
    classifier = _classifiers.get(str(state_dir))
    if classifier and classifier._last_phase:
        return PhaseClassification(phase=classifier._last_phase)
    return None


def get_phase_modulation(phase: CognitivePhase, mode: str) -> float:
    """Get the weight modulation factor for a mode in a given phase."""
    return PHASE_MODULATIONS.get(phase, {}).get(mode, 1.0)
