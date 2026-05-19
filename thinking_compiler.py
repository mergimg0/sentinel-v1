"""Thinking Block Compiler -- structured segment classification for thinking blocks.

Classifies thinking block text into 7 typed segments:
    HYPOTHESIS | EVALUATION | DECISION | UNCERTAINTY
    CROSS_REFERENCE | SELF_CORRECTION | TACTIC_DEPLOYMENT | OPAQUE

Four output channels:
    Ch1: Uncertainty Map — hedged claims with resolution tracking
    Ch2: Contrastive Pairs — chosen vs rejected hypothesis (free training signal)
    Ch3: Cross-Reference Graph — concept connections
    Ch4: Tactic Usage Log — reasoning pattern deployments

Performance: <100ms per block (regex-based, no LLM calls).
Data source: thinking_blocks.jsonl (proxy) for full text.

Section 3 of SPEC_THINKING_BLOCK_COMPILER.md
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Optional
from uuid import uuid4

from pydantic import BaseModel, Field

logger = logging.getLogger("sentinel.thinking_compiler")


# --- Data Models ---

class SegmentType(str, Enum):
    HYPOTHESIS = "hypothesis"
    EVALUATION = "evaluation"
    DECISION = "decision"
    UNCERTAINTY = "uncertainty"
    CROSS_REFERENCE = "cross_reference"
    SELF_CORRECTION = "self_correction"
    TACTIC_DEPLOYMENT = "tactic_deployment"
    OPAQUE = "opaque"


class ThinkingSegment(BaseModel):
    """A classified segment of a thinking block."""
    segment_id: str = Field(default_factory=lambda: str(uuid4())[:12])
    segment_type: SegmentType = SegmentType.OPAQUE
    text: str = ""
    start_offset: int = 0
    end_offset: int = 0
    confidence: float = 0.0
    extracted_entities: list[str] = Field(default_factory=list)


class UncertaintyEntry(BaseModel):
    """An uncertainty extracted from a thinking block."""
    claim: str = ""
    alternatives: list[str] = Field(default_factory=list)
    resolved: bool = False
    resolution: str = ""
    calibration: Optional[float] = None
    block_id: str = ""
    turn: int = 0


class ContrastivePair(BaseModel):
    """A chosen vs rejected hypothesis pair."""
    chosen: str = ""
    rejected: list[str] = Field(default_factory=list)
    rejection_reason: str = ""
    confidence: float = 0.0
    block_id: str = ""
    turn: int = 0


class CrossReferenceEdge(BaseModel):
    """A connection between concepts extracted from thinking."""
    source_concept: str = ""
    target_concept: str = ""
    relationship: str = ""  # "analogy" | "causation" | "contradiction" | "extension"
    block_id: str = ""
    turn: int = 0
    domain: str = ""


class TacticUsage(BaseModel):
    """A record of a tactic being deployed."""
    tactic_pattern: str = ""
    domain: str = "general"
    block_id: str = ""
    turn: int = 0
    outcome_correct: Optional[bool] = None


class CompilationResult(BaseModel):
    """Output of compiling a single thinking block."""
    block_id: str = ""
    session_id: str = ""
    project_id: str = ""
    turn: int = 0
    block_length: int = 0
    segments: list[ThinkingSegment] = Field(default_factory=list)
    uncertainties: list[UncertaintyEntry] = Field(default_factory=list)
    contrastive_pairs: list[ContrastivePair] = Field(default_factory=list)
    cross_references: list[CrossReferenceEdge] = Field(default_factory=list)
    tactic_usages: list[TacticUsage] = Field(default_factory=list)
    compilation_time_ms: int = 0
    extraction_yield: float = 0.0
    compiled_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    contrastive_richness: float = 0.0
    cross_reference_novelty: float = 0.0
    uncertainty_calibration: float = 0.0


# --- Segment Classifier ---

# Ordered by specificity: most specific patterns first.
SEGMENT_PATTERNS: list[tuple[re.Pattern, SegmentType, float]] = [
    # SELF_CORRECTION (highest specificity — interruption markers)
    (re.compile(
        r"(?:^|\n)\s*(?:wait|no|actually|hold on|I was wrong|that won't work|"
        r"let me (?:rethink|reconsider|go back|start over))",
        re.IGNORECASE | re.MULTILINE
    ), SegmentType.SELF_CORRECTION, 0.90),

    # CROSS_REFERENCE (linking markers)
    (re.compile(
        r"(?:this (?:connects|maps|relates|is similar|is analogous|parallels) to|"
        r"as (?:in|with) the previous|same (?:pattern|approach|structure) as|"
        r"reminiscent of|just like)",
        re.IGNORECASE
    ), SegmentType.CROSS_REFERENCE, 0.85),

    # TACTIC_DEPLOYMENT (procedural application markers)
    (re.compile(
        r"(?:check (?:if|whether|that)|verify (?:that|the)|"
        r"apply the .{5,50} (?:pattern|approach|method|rule|heuristic|test)|"
        r"(?:standard|typical|usual) (?:approach|procedure|check) (?:is|here)|"
        r"(?:following|using) the .{5,50} (?:protocol|framework|procedure))",
        re.IGNORECASE
    ), SegmentType.TACTIC_DEPLOYMENT, 0.80),

    # DECISION (definitive language after deliberation)
    (re.compile(
        r"(?:I'll (?:go with|use|choose|pick|try|implement|proceed)|"
        r"the (?:best|right|correct|clear) (?:approach|solution|answer|path) "
        r"(?:is|would be|seems to be)|"
        r"(?:going|proceeding|moving forward) with|"
        r"(?:chosen|selected|decided|settled on))",
        re.IGNORECASE
    ), SegmentType.DECISION, 0.85),

    # UNCERTAINTY (hedging markers)
    (re.compile(
        r"(?:I'm not (?:sure|certain|confident)|"
        r"(?:might|could|may) (?:be|not (?:be|work))|"
        r"(?:uncertain|unclear|ambiguous)|"
        r"(?:hard to (?:tell|say|know))|"
        r"(?:it's possible|there's a chance|on the other hand)|"
        r"(?:tricky|risky|complicated) (?:because|since|as))",
        re.IGNORECASE
    ), SegmentType.UNCERTAINTY, 0.85),

    # EVALUATION (evidence analysis)
    (re.compile(
        r"(?:looking at|the evidence (?:shows|suggests|indicates)|"
        r"based on|according to|the (?:data|output|result|file) (?:shows|says|reveals)|"
        r"(?:analyzing|examining|reviewing|inspecting) (?:the|this))",
        re.IGNORECASE
    ), SegmentType.EVALUATION, 0.80),

    # HYPOTHESIS (exploratory reasoning)
    (re.compile(
        r"(?:I think|this (?:might|could|may) be|"
        r"let me (?:consider|think about|try)|"
        r"(?:perhaps|maybe|possibly)|"
        r"what if|suppose|hypothesis)",
        re.IGNORECASE
    ), SegmentType.HYPOTHESIS, 0.75),
]

# Sentence-boundary splitter
SENTENCE_BOUNDARY = re.compile(r'(?<=[.!?])\s+(?=[A-Z])|(?<=\n)\s*(?=\S)')

# Entity extraction patterns
ENTITY_PATTERN = re.compile(r'[\w./]+\.\w{1,5}(?::\d+)?|`[^`]+`|(?:def|class|function)\s+(\w+)')

# Cross-reference relationship patterns
RELATION_PATTERNS = {
    "analogy": re.compile(r"similar|like|analogous|parallels|same", re.I),
    "causation": re.compile(r"because|caused|leads to|results in|therefore", re.I),
    "contradiction": re.compile(r"but|however|contradict|conflict|disagree", re.I),
    "extension": re.compile(r"builds? on|extends?|adds? to|furthermore|also", re.I),
}


class SegmentClassifier:
    """Classifies thinking block text into typed segments."""

    def classify_block(self, text: str) -> list[ThinkingSegment]:
        """Split and classify a thinking block into segments."""
        if not text or not text.strip():
            return []

        sentences = self._split_sentences(text)
        classified: list[tuple[str, SegmentType, float, int, int]] = []

        for sent_text, start, end in sentences:
            seg_type, confidence = self._classify_sentence(sent_text)
            classified.append((sent_text, seg_type, confidence, start, end))

        return self._merge_adjacent(classified)

    def _split_sentences(self, text: str) -> list[tuple[str, int, int]]:
        """Split text into (sentence, start_offset, end_offset) tuples."""
        boundaries = [0] + [m.start() for m in SENTENCE_BOUNDARY.finditer(text)] + [len(text)]
        result = []
        for i in range(len(boundaries) - 1):
            start = boundaries[i]
            end = boundaries[i + 1]
            sent = text[start:end].strip()
            if sent:
                result.append((sent, start, end))
        return result

    def _classify_sentence(self, sentence: str) -> tuple[SegmentType, float]:
        """Classify a single sentence. First matching pattern wins."""
        for pattern, seg_type, base_confidence in SEGMENT_PATTERNS:
            if pattern.search(sentence):
                return seg_type, base_confidence
        return SegmentType.OPAQUE, 0.3

    def _merge_adjacent(
        self,
        classified: list[tuple[str, SegmentType, float, int, int]],
    ) -> list[ThinkingSegment]:
        """Merge adjacent sentences with the same type into segments."""
        if not classified:
            return []

        segments: list[ThinkingSegment] = []
        current_text = classified[0][0]
        current_type = classified[0][1]
        current_conf = classified[0][2]
        current_start = classified[0][3]
        current_end = classified[0][4]

        for text, seg_type, conf, start, end in classified[1:]:
            if seg_type == current_type:
                current_text += " " + text
                current_end = end
                current_conf = max(current_conf, conf)
            else:
                entities = self._extract_entities(current_text)
                segments.append(ThinkingSegment(
                    segment_type=current_type,
                    text=current_text,
                    start_offset=current_start,
                    end_offset=current_end,
                    confidence=current_conf,
                    extracted_entities=entities,
                ))
                current_text = text
                current_type = seg_type
                current_conf = conf
                current_start = start
                current_end = end

        entities = self._extract_entities(current_text)
        segments.append(ThinkingSegment(
            segment_type=current_type,
            text=current_text,
            start_offset=current_start,
            end_offset=current_end,
            confidence=current_conf,
            extracted_entities=entities,
        ))

        return segments

    @staticmethod
    def _extract_entities(text: str) -> list[str]:
        """Extract named entities from text."""
        entities = []
        for match in ENTITY_PATTERN.finditer(text):
            entity = match.group(1) if match.group(1) else match.group(0)
            if entity and entity not in entities and len(entity) > 2:
                entities.append(entity)
        return entities[:10]


# --- Channel Extractors ---

class ChannelExtractor:
    """Extracts the 4 signal channels from classified segments."""

    def extract_uncertainties(self, segments: list[ThinkingSegment]) -> list[UncertaintyEntry]:
        """Ch1: Extract uncertainty map from UNCERTAINTY segments."""
        results = []
        for i, seg in enumerate(segments):
            if seg.segment_type != SegmentType.UNCERTAINTY:
                continue
            resolved = False
            resolution = ""
            for j in range(i + 1, min(i + 5, len(segments))):
                if segments[j].segment_type == SegmentType.DECISION:
                    resolved = True
                    resolution = segments[j].text[:200]
                    break
            results.append(UncertaintyEntry(
                claim=seg.text[:300],
                alternatives=seg.extracted_entities,
                resolved=resolved,
                resolution=resolution,
            ))
        return results

    def extract_contrastive_pairs(self, segments: list[ThinkingSegment]) -> list[ContrastivePair]:
        """Ch2: Extract contrastive pairs from H->E->D chains."""
        results = []
        hypotheses: list[str] = []
        evaluation_text = ""

        for seg in segments:
            if seg.segment_type == SegmentType.HYPOTHESIS:
                hypotheses.append(seg.text[:200])
            elif seg.segment_type == SegmentType.EVALUATION:
                evaluation_text = seg.text[:300]
            elif seg.segment_type == SegmentType.DECISION and hypotheses:
                chosen = seg.text[:200]
                rejected = [h for h in hypotheses if h != chosen]
                if rejected:
                    results.append(ContrastivePair(
                        chosen=chosen,
                        rejected=rejected,
                        rejection_reason=evaluation_text or "implicit",
                        confidence=seg.confidence,
                    ))
                hypotheses = []
                evaluation_text = ""

        return results

    def extract_cross_references(self, segments: list[ThinkingSegment]) -> list[CrossReferenceEdge]:
        """Ch3: Extract cross-reference edges from CROSS_REFERENCE segments."""
        results = []
        for seg in segments:
            if seg.segment_type != SegmentType.CROSS_REFERENCE:
                continue
            relationship = "analogy"
            for rel_type, pattern in RELATION_PATTERNS.items():
                if pattern.search(seg.text):
                    relationship = rel_type
                    break
            entities = seg.extracted_entities
            if len(entities) >= 2:
                results.append(CrossReferenceEdge(
                    source_concept=entities[0],
                    target_concept=entities[1],
                    relationship=relationship,
                ))
            elif entities:
                results.append(CrossReferenceEdge(
                    source_concept=entities[0],
                    target_concept=seg.text[:100],
                    relationship=relationship,
                ))
        return results

    def extract_tactic_usages(self, segments: list[ThinkingSegment],
                              domain: str = "general") -> list[TacticUsage]:
        """Ch4: Extract tactic usage log from TACTIC_DEPLOYMENT segments."""
        results = []
        for seg in segments:
            if seg.segment_type != SegmentType.TACTIC_DEPLOYMENT:
                continue
            results.append(TacticUsage(
                tactic_pattern=seg.text[:300],
                domain=domain,
            ))
        return results


# --- Incremental Compiler ---

class ThinkingBlockCompiler:
    """Incremental compiler: processes blocks as they arrive."""

    def __init__(self, state_dir: Path):
        self._classifier = SegmentClassifier()
        self._extractor = ChannelExtractor()
        self._state_dir = state_dir
        self._results_path = state_dir / "compiler_results.jsonl"

    def compile_block(
        self,
        text: str,
        block_id: str = "",
        session_id: str = "",
        project_id: str = "",
        turn: int = 0,
        domain: str = "general",
    ) -> CompilationResult:
        """Compile a single thinking block. Budget: <100ms."""
        t0 = time.monotonic()

        segments = self._classifier.classify_block(text)
        uncertainties = self._extractor.extract_uncertainties(segments)
        contrastive_pairs = self._extractor.extract_contrastive_pairs(segments)
        cross_references = self._extractor.extract_cross_references(segments)
        tactic_usages = self._extractor.extract_tactic_usages(segments, domain)

        total_segments = len(segments)
        classifiable = sum(1 for s in segments if s.segment_type != SegmentType.OPAQUE)
        extraction_yield = classifiable / max(1, total_segments)

        block_len = len(text)
        contrastive_richness = len(contrastive_pairs) / max(1, block_len / 1000)

        resolved = sum(1 for u in uncertainties if u.resolved)
        uncertainty_calibration = resolved / max(1, len(uncertainties))

        elapsed_ms = int((time.monotonic() - t0) * 1000)

        result = CompilationResult(
            block_id=block_id or str(uuid4())[:12],
            session_id=session_id,
            project_id=project_id,
            turn=turn,
            block_length=block_len,
            segments=segments,
            uncertainties=uncertainties,
            contrastive_pairs=contrastive_pairs,
            cross_references=cross_references,
            tactic_usages=tactic_usages,
            compilation_time_ms=elapsed_ms,
            extraction_yield=extraction_yield,
            contrastive_richness=contrastive_richness,
            uncertainty_calibration=uncertainty_calibration,
        )

        self._persist(result)
        return result

    def _persist(self, result: CompilationResult) -> None:
        """Append compilation result to JSONL log."""
        self._results_path.parent.mkdir(parents=True, exist_ok=True)
        with self._results_path.open("a") as f:
            f.write(result.model_dump_json() + "\n")

    def read_recent(self, n: int = 50) -> list[CompilationResult]:
        """Read recent compilation results."""
        if not self._results_path.exists():
            return []
        results = []
        for line in reversed(self._results_path.read_text().strip().split("\n")):
            if line.strip():
                try:
                    results.append(CompilationResult.model_validate_json(line))
                except Exception:
                    continue
            if len(results) >= n:
                break
        return list(reversed(results))

    def stats(self) -> dict:
        """Compute compilation statistics."""
        results = self.read_recent(1000)
        if not results:
            return {"blocks_compiled": 0}

        seg_dist: dict[str, int] = {}
        total_segments = 0
        total_yield = 0.0
        total_time = 0
        total_contrastive = 0
        total_uncertainties = 0
        total_cross_refs = 0
        total_tactics = 0

        for r in results:
            for s in r.segments:
                seg_dist[s.segment_type.value] = seg_dist.get(s.segment_type.value, 0) + 1
                total_segments += 1
            total_yield += r.extraction_yield
            total_time += r.compilation_time_ms
            total_contrastive += len(r.contrastive_pairs)
            total_uncertainties += len(r.uncertainties)
            total_cross_refs += len(r.cross_references)
            total_tactics += len(r.tactic_usages)

        n = len(results)
        return {
            "blocks_compiled": n,
            "total_segments": total_segments,
            "segment_type_distribution": seg_dist,
            "mean_extraction_yield": round(total_yield / n, 3),
            "mean_compilation_time_ms": round(total_time / n, 1),
            "contrastive_pairs_total": total_contrastive,
            "uncertainties_total": total_uncertainties,
            "cross_references_total": total_cross_refs,
            "tactic_usages_total": total_tactics,
        }


# --- Module-level API ---

_compilers: dict[str, ThinkingBlockCompiler] = {}


def get_compiler(state_dir: Path) -> ThinkingBlockCompiler:
    key = str(state_dir)
    if key not in _compilers:
        _compilers[key] = ThinkingBlockCompiler(state_dir)
    return _compilers[key]
