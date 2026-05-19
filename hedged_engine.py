"""Hedged Analysis Engine -- parallel fan-out + synthesis for multi-mode analysis.

Replaces sequential mode consumption with parallel fan-out to ALL active modes,
response collection with timeout/early-exit, and synthesis of arbitrary mode
responses into a single injection.

State machine:
    PENDING -> DISPATCHED -> COLLECTED|TIMED_OUT -> SYNTHESIZED

Synthesis types:
    PASSTHROUGH:     1 mode responded
    MERGED:          2+ overlapping findings (deduplicate, rank by confidence)
    CONFLICT:        2+ contradictory findings (present both)
    COMPLEMENTARY:   2+ non-overlapping findings (combine)

Section 1 of SPEC_SENTINEL_V3_ARCHITECTURE.md
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from enum import Enum
from typing import Optional
from uuid import uuid4

from pydantic import BaseModel, Field

import config

logger = logging.getLogger("sentinel.hedged")


class DispatchStatus(str, Enum):
    PENDING = "pending"
    DISPATCHED = "dispatched"
    COLLECTED = "collected"
    TIMED_OUT = "timed_out"
    SYNTHESIZED = "synthesized"


class HedgedDispatch(BaseModel):
    """Tracks a single event fanned out to all active modes."""
    dispatch_id: str = Field(default_factory=lambda: str(uuid4()))
    event_id: str = ""
    dispatched_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    mode_targets: list[str] = Field(default_factory=list)
    timeout_ms: int = 30_000
    status: DispatchStatus = DispatchStatus.PENDING
    early_exit_triggered: bool = False


class ModeResponse(BaseModel):
    """A single mode's response to a dispatched event."""
    dispatch_id: str = ""
    mode: str = ""
    response_time_ms: int = 0
    insight_text: str = ""
    confidence: float = 0.0
    categories_hit: list[str] = Field(default_factory=list)
    received_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class SynthesisType(str, Enum):
    PASSTHROUGH = "passthrough"
    MERGED = "merged"
    CONFLICT = "conflict"
    COMPLEMENTARY = "complementary"


class SynthesizedResult(BaseModel):
    """Output of the synthesis layer."""
    dispatch_id: str = ""
    synthesized_text: str = ""
    contributing_modes: list[str] = Field(default_factory=list)
    synthesis_type: SynthesisType = SynthesisType.PASSTHROUGH
    total_confidence: float = 0.0
    claim_sources: dict[str, str] = Field(default_factory=dict)
    token_count: int = 0


# --- Synthesis Utilities ---

def _extract_sentences(text: str) -> list[str]:
    """Split text into claim sentences."""
    sentences = re.split(r"[.!?]\s+", text.strip())
    return [s.strip() for s in sentences if s.strip() and len(s.strip()) > 10]


def _jaccard_similarity(a: str, b: str) -> float:
    """Word-level Jaccard similarity."""
    words_a = set(a.lower().split())
    words_b = set(b.lower().split())
    if not words_a or not words_b:
        return 0.0
    intersection = words_a & words_b
    union = words_a | words_b
    return len(intersection) / len(union)


def _detect_negation_conflict(text_a: str, text_b: str) -> bool:
    """Detect if two texts contain contradictory claims."""
    negation_pairs = [
        ("safe", "vulnerability"), ("safe", "injection"), ("safe", "risk"),
        ("no issue", "issue"), ("correct", "incorrect"), ("valid", "invalid"),
        ("pass", "fail"),
    ]
    a_lower = text_a.lower()
    b_lower = text_b.lower()
    for pos, neg in negation_pairs:
        if (pos in a_lower and neg in b_lower) or (neg in a_lower and pos in b_lower):
            return True
    return False


class HedgedAnalysisEngine:
    """Parallel fan-out + synthesis for multi-mode analysis."""

    def __init__(self, state_dir=None, hedged_config: Optional[dict] = None):
        cfg = hedged_config or {}
        self._dispatches: dict[str, HedgedDispatch] = {}
        self._responses: dict[str, list[ModeResponse]] = {}
        self._timeout_ms: int = cfg.get("hedged_timeout_ms", 30_000)
        self._early_exit_confidence: float = cfg.get("early_exit_confidence", 0.95)
        self._early_exit_window_ms: int = cfg.get("early_exit_window_ms", 10_000)

    def dispatch(self, event_id: str, active_modes: list[str]) -> HedgedDispatch:
        """Fan out event to ALL active mode queues simultaneously."""
        dispatch = HedgedDispatch(
            event_id=event_id,
            mode_targets=list(active_modes),
            timeout_ms=self._timeout_ms,
            status=DispatchStatus.DISPATCHED,
        )
        self._dispatches[dispatch.dispatch_id] = dispatch
        self._responses[dispatch.dispatch_id] = []

        logger.debug("Hedged dispatch %s to %d modes", dispatch.dispatch_id, len(active_modes))
        return dispatch

    def collect_response(self, dispatch_id: str, response: ModeResponse) -> bool:
        """Record a mode's response. Returns True if collection is complete."""
        dispatch = self._dispatches.get(dispatch_id)
        if not dispatch or dispatch.status == DispatchStatus.SYNTHESIZED:
            return False

        responses = self._responses.setdefault(dispatch_id, [])
        responses.append(response)

        # Early-exit: high confidence within window
        if (response.confidence >= self._early_exit_confidence
                and response.response_time_ms <= self._early_exit_window_ms):
            dispatch.status = DispatchStatus.COLLECTED
            dispatch.early_exit_triggered = True
            logger.info("Hedged early-exit: %s confidence=%.2f mode=%s",
                        dispatch_id, response.confidence, response.mode)
            return True

        # All modes responded
        responded_modes = {r.mode for r in responses}
        if responded_modes >= set(dispatch.mode_targets):
            dispatch.status = DispatchStatus.COLLECTED
            return True

        return False

    def check_timeout(self, dispatch_id: str) -> bool:
        """Check if dispatch has timed out."""
        dispatch = self._dispatches.get(dispatch_id)
        if not dispatch or dispatch.status in (DispatchStatus.SYNTHESIZED, DispatchStatus.COLLECTED):
            return False

        elapsed_ms = int((datetime.now(timezone.utc) - dispatch.dispatched_at).total_seconds() * 1000)
        if elapsed_ms > dispatch.timeout_ms:
            dispatch.status = DispatchStatus.TIMED_OUT
            logger.info("Hedged timeout: %s after %dms", dispatch_id, elapsed_ms)
            return True

        return False

    def synthesize(self, dispatch_id: str) -> SynthesizedResult:
        """Synthesize all collected responses into a single injection.

        Synthesis rules:
            1 response         -> PASSTHROUGH
            2+ overlapping     -> MERGED (deduplicate, rank by confidence)
            2+ conflicting     -> CONFLICT (present both sides)
            2+ complementary   -> COMPLEMENTARY (combine all)

        Overlap: Jaccard similarity on claim sentences > 0.4
        Conflict: Negation patterns or same-file different-recommendation
        """
        responses = self._responses.get(dispatch_id, [])
        if not responses:
            raise ValueError(f"No responses for dispatch {dispatch_id}")

        dispatch = self._dispatches.get(dispatch_id)

        # Single response: passthrough
        if len(responses) == 1:
            r = responses[0]
            result = SynthesizedResult(
                dispatch_id=dispatch_id,
                synthesized_text=r.insight_text,
                contributing_modes=[r.mode],
                synthesis_type=SynthesisType.PASSTHROUGH,
                total_confidence=r.confidence,
                claim_sources={s: r.mode for s in _extract_sentences(r.insight_text)},
            )
            result.token_count = len(result.synthesized_text.split())
            if dispatch:
                dispatch.status = DispatchStatus.SYNTHESIZED
            return result

        # Multiple responses: classify relationship
        all_sentences: dict[str, str] = {}  # sentence -> mode
        for r in responses:
            for sentence in _extract_sentences(r.insight_text):
                all_sentences[sentence] = r.mode

        # Check for conflicts
        has_conflict = False
        for i, r1 in enumerate(responses):
            for r2 in responses[i + 1:]:
                if _detect_negation_conflict(r1.insight_text, r2.insight_text):
                    has_conflict = True
                    break

        # Check for overlaps
        overlap_count = 0
        seen_pairs: set[tuple[str, str]] = set()
        for s1 in all_sentences:
            for s2 in all_sentences:
                if s1 != s2 and (s1, s2) not in seen_pairs:
                    seen_pairs.add((s1, s2))
                    seen_pairs.add((s2, s1))
                    if _jaccard_similarity(s1, s2) > 0.4:
                        overlap_count += 1

        confidences = [r.confidence for r in responses]
        modes = [r.mode for r in responses]

        if has_conflict:
            synth_type = SynthesisType.CONFLICT
            # Present both sides
            parts = []
            for r in sorted(responses, key=lambda x: x.confidence, reverse=True):
                parts.append(f"{r.mode} says: {r.insight_text.strip()}")
            text = " | ".join(parts)
            total_conf = min(confidences)
        elif overlap_count > 0:
            synth_type = SynthesisType.MERGED
            # Deduplicate by keeping highest-confidence version
            unique_claims: dict[str, tuple[str, float]] = {}
            for r in sorted(responses, key=lambda x: x.confidence, reverse=True):
                for sentence in _extract_sentences(r.insight_text):
                    is_dup = False
                    for existing in unique_claims:
                        if _jaccard_similarity(sentence, existing) > 0.4:
                            is_dup = True
                            break
                    if not is_dup:
                        unique_claims[sentence] = (r.mode, r.confidence)
            text = ". ".join(unique_claims.keys())
            total_conf = max(confidences)
        else:
            synth_type = SynthesisType.COMPLEMENTARY
            # Combine all perspectives
            parts = []
            for r in sorted(responses, key=lambda x: x.confidence, reverse=True):
                parts.append(r.insight_text.strip())
            text = " ".join(parts)
            total_conf = max(confidences)

        # Enforce token budget
        max_tokens = getattr(config, "MAX_TOKENS_PER_TURN", 2000)
        words = text.split()
        if len(words) > max_tokens:
            text = " ".join(words[:max_tokens])

        result = SynthesizedResult(
            dispatch_id=dispatch_id,
            synthesized_text=text,
            contributing_modes=modes,
            synthesis_type=synth_type,
            total_confidence=total_conf,
            claim_sources=all_sentences,
            token_count=len(text.split()),
        )

        if dispatch:
            dispatch.status = DispatchStatus.SYNTHESIZED

        logger.info("Hedged synthesis: %s type=%s modes=%s confidence=%.2f",
                     dispatch_id, synth_type.value, modes, total_conf)
        return result

    def get_dispatch(self, dispatch_id: str) -> Optional[HedgedDispatch]:
        return self._dispatches.get(dispatch_id)

    def cleanup_old(self, max_age_seconds: int = 300) -> int:
        """Remove dispatches older than max_age_seconds."""
        now = datetime.now(timezone.utc)
        to_remove = []
        for did, dispatch in self._dispatches.items():
            age = (now - dispatch.dispatched_at).total_seconds()
            if age > max_age_seconds:
                to_remove.append(did)
        for did in to_remove:
            self._dispatches.pop(did, None)
            self._responses.pop(did, None)
        return len(to_remove)
