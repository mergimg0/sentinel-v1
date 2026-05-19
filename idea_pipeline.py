"""Idea Amplification Pipeline -- 6-stage intent-to-injection pipeline.

Stages:
  1. Intent Classification (rules-based, <200ms)
  2. Creative Expansion (LLM expansion, <2000ms)
  3. Codebase Contextualization (index lookups, <500ms)
  4. Specification Generation (LLM spec, <1500ms)
  5. Historical Validation (memory graph query, <500ms)
  6. Synthesized Injection (format + queue, <300ms)

Gate conditions control stage progression. Non-actionable intents
(explore, research, review) pass through without amplification.

Section 7 of SPEC_SENTINEL_V3_ARCHITECTURE.md
"""

from __future__ import annotations

import logging
import re
import time
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field

logger = logging.getLogger("sentinel.idea_pipeline")


class IntentType(str, Enum):
    EXPLORE = "explore"
    IMPLEMENT = "implement"
    DEBUG = "debug"
    RESEARCH = "research"
    REVIEW = "review"
    CREATE = "create"


class IntentPacket(BaseModel):
    intent_type: IntentType = IntentType.EXPLORE
    entities: list[str] = Field(default_factory=list)
    raw_text: str = ""
    confidence: float = 0.0


class CreativeInterpretation(BaseModel):
    summary: str = ""
    approach: str = ""
    scope: str = "single_file"  # "single_file" | "multi_file" | "architectural"
    novelty_score: float = 0.0


class ImplementationSpec(BaseModel):
    identifier: str = ""
    approach: str = ""
    files: list[str] = Field(default_factory=list)
    tests: list[str] = Field(default_factory=list)
    expected_impact: str = ""
    verification: str = ""
    risks: list[str] = Field(default_factory=list)
    rollback: str = ""


class AmplifiedResult(BaseModel):
    original_intent: IntentPacket = Field(default_factory=IntentPacket)
    surviving_interpretations: list[CreativeInterpretation] = Field(default_factory=list)
    spec: Optional[ImplementationSpec] = None
    historical_warnings: list[str] = Field(default_factory=list)
    historical_boosts: list[str] = Field(default_factory=list)
    stage_reached: int = 0
    latency_ms: int = 0


# --- Gate Conditions ---

GATE_CONDITIONS = {
    "1_to_2": lambda packet: packet.intent_type in {
        IntentType.IMPLEMENT, IntentType.CREATE, IntentType.DEBUG
    },
    "2_to_3": lambda interpretations: len(interpretations) >= 2,
    "3_to_4": lambda surviving: len(surviving) >= 1,
    "4_to_5": lambda _: True,
    "5_to_6": lambda _: True,
}


# --- Stage 1: Intent Classification ---

# Pattern matchers for intent classification
INTENT_PATTERNS: dict[IntentType, list[re.Pattern]] = {
    IntentType.IMPLEMENT: [
        re.compile(r"\b(add|implement|create|build|make)\b", re.IGNORECASE),
        re.compile(r"\b(feature|endpoint|handler|middleware)\b", re.IGNORECASE),
    ],
    IntentType.DEBUG: [
        re.compile(r"\b(fix|debug|broken|failing|error|crash|bug)\b", re.IGNORECASE),
        re.compile(r"\b(doesn.t work|not working|issue)\b", re.IGNORECASE),
    ],
    IntentType.CREATE: [
        re.compile(r"\b(new file|scaffold|generate|init|setup|bootstrap)\b", re.IGNORECASE),
        re.compile(r"\b(create a|write a|start a)\b", re.IGNORECASE),
    ],
    IntentType.EXPLORE: [
        re.compile(r"\b(how does|explain|understand|what is|show me)\b", re.IGNORECASE),
        re.compile(r"\b(explore|investigate|look at|check)\b", re.IGNORECASE),
    ],
    IntentType.REVIEW: [
        re.compile(r"\b(review|audit|inspect|verify|validate)\b", re.IGNORECASE),
    ],
    IntentType.RESEARCH: [
        re.compile(r"\b(research|find out|compare|benchmark|evaluate)\b", re.IGNORECASE),
    ],
}

# Entity extraction patterns
ENTITY_PATTERNS = [
    re.compile(r"[\w./]+\.\w{1,5}(?::\d+)?"),  # file.ext or file.ext:line
    re.compile(r"\b(?:def|class|function|const|var|let)\s+(\w+)"),  # symbols
]


def classify_intent(prompt: str) -> IntentPacket:
    """Stage 1: Classify user intent from prompt text. <200ms."""
    scores: dict[IntentType, float] = {}

    for intent_type, patterns in INTENT_PATTERNS.items():
        score = 0.0
        for pattern in patterns:
            matches = pattern.findall(prompt)
            score += len(matches) * 0.3
        scores[intent_type] = score

    # Pick highest-scoring intent
    if scores:
        best = max(scores, key=lambda k: scores[k])
        confidence = min(0.95, scores[best])
    else:
        best = IntentType.EXPLORE
        confidence = 0.3

    # Extract entities
    entities = []
    for pattern in ENTITY_PATTERNS:
        for match in pattern.finditer(prompt):
            entity = match.group(0) if match.lastindex is None else match.group(1)
            if entity and entity not in entities and len(entity) > 2:
                entities.append(entity)

    return IntentPacket(
        intent_type=best,
        entities=entities[:10],
        raw_text=prompt,
        confidence=confidence,
    )


# --- Stage 2: Creative Expansion ---

def expand_interpretations(packet: IntentPacket) -> list[CreativeInterpretation]:
    """Stage 2: Generate multiple creative interpretations.

    In production: LLM call (Haiku) for creative expansion.
    Current: rules-based generation of 2-3 interpretations.
    """
    interpretations = []

    if packet.intent_type == IntentType.IMPLEMENT:
        interpretations.append(CreativeInterpretation(
            summary=f"Direct implementation of: {packet.raw_text[:100]}",
            approach="Add new code to existing module",
            scope="single_file",
            novelty_score=0.3,
        ))
        interpretations.append(CreativeInterpretation(
            summary=f"Modular approach: extract interface for {', '.join(packet.entities[:3])}",
            approach="Create interface + implementation in separate files",
            scope="multi_file",
            novelty_score=0.6,
        ))
    elif packet.intent_type == IntentType.DEBUG:
        interpretations.append(CreativeInterpretation(
            summary=f"Root cause analysis of: {packet.raw_text[:100]}",
            approach="Trace error through call chain, add targeted fix",
            scope="single_file",
            novelty_score=0.2,
        ))
        interpretations.append(CreativeInterpretation(
            summary=f"Defensive fix with regression test for: {', '.join(packet.entities[:3])}",
            approach="Fix + add test covering the failure mode",
            scope="multi_file",
            novelty_score=0.5,
        ))
    elif packet.intent_type == IntentType.CREATE:
        interpretations.append(CreativeInterpretation(
            summary=f"Scaffold: {packet.raw_text[:100]}",
            approach="Generate file structure with boilerplate",
            scope="multi_file",
            novelty_score=0.4,
        ))
        interpretations.append(CreativeInterpretation(
            summary=f"TDD approach: write tests first for {', '.join(packet.entities[:3])}",
            approach="Tests → implementation → integration",
            scope="multi_file",
            novelty_score=0.7,
        ))
    else:
        interpretations.append(CreativeInterpretation(
            summary=packet.raw_text[:100],
            approach="Direct execution",
            scope="single_file",
            novelty_score=0.1,
        ))

    return interpretations


# --- Stage 3: Codebase Contextualization ---

def contextualize_with_codebase(
    interpretations: list[CreativeInterpretation],
    entities: list[str],
    codebase_files: Optional[list[str]] = None,
) -> list[CreativeInterpretation]:
    """Stage 3: Filter interpretations against codebase reality.

    Uses search preheater index to check:
    - Do referenced files exist?
    - Is the scope realistic given codebase size?
    """
    if not codebase_files:
        return interpretations  # No index available, pass all through

    surviving = []
    file_set = set(f.lower() for f in codebase_files)

    for interp in interpretations:
        # Check if entities reference existing files
        entity_files = [e for e in entities if "." in e and e.lower() in file_set]
        if entity_files or interp.scope == "single_file":
            surviving.append(interp)
        elif interp.scope == "multi_file":
            # Multi-file changes are more speculative but still valid
            surviving.append(interp)
        # Architectural changes pass regardless

    return surviving if surviving else interpretations[:1]  # Always keep at least 1


# --- Stage 4: Specification Generation ---

def generate_spec(
    interpretation: CreativeInterpretation,
    entities: list[str],
) -> ImplementationSpec:
    """Stage 4: Generate implementation specification.

    In production: LLM call (Haiku) for structured spec.
    Current: rules-based spec generation.
    """
    return ImplementationSpec(
        identifier=f"spec-{hash(interpretation.summary) % 10000:04d}",
        approach=interpretation.approach,
        files=entities[:5],
        tests=[f"test_{e.replace('.', '_')}" for e in entities[:3] if "." in e],
        expected_impact=f"{interpretation.scope} change",
        verification=f"Run tests for {', '.join(entities[:3])}",
        risks=["Verify no regressions in dependent modules"],
        rollback="Revert commit",
    )


# --- Stage 5: Historical Validation ---

def validate_with_history(
    spec: ImplementationSpec,
    memory_findings: Optional[list[dict]] = None,
) -> tuple[list[str], list[str]]:
    """Stage 5: Check spec against historical findings.

    Returns: (warnings, boosts)
    """
    warnings = []
    boosts = []

    if not memory_findings:
        return warnings, boosts

    for finding in memory_findings[:20]:
        content = finding.get("content", "").lower()
        entry_type = finding.get("entry_type", "")

        # Check if any spec files were mentioned in past failures
        for f in spec.files:
            basename = f.rsplit("/", 1)[-1] if "/" in f else f
            if basename.lower() in content:
                if entry_type in ("learning", "adopted"):
                    boosts.append(f"Past success with {basename}: {content[:100]}")
                elif "fail" in content or "broke" in content or "bug" in content:
                    warnings.append(f"Past issue with {basename}: {content[:100]}")

    return warnings[:3], boosts[:3]


# --- Full Pipeline ---

class IdeaAmplificationPipeline:
    """6-stage idea amplification pipeline."""

    def __init__(self, codebase_files: Optional[list[str]] = None,
                 memory_findings: Optional[list[dict]] = None):
        self._codebase_files = codebase_files
        self._memory_findings = memory_findings

    def run(self, prompt: str) -> AmplifiedResult:
        """Execute full pipeline with gate conditions."""
        start = time.time()
        result = AmplifiedResult()

        # Stage 1: Intent Classification
        packet = classify_intent(prompt)
        result.original_intent = packet
        result.stage_reached = 1

        # Gate 1→2: Only amplify actionable intents
        if not GATE_CONDITIONS["1_to_2"](packet):
            result.latency_ms = int((time.time() - start) * 1000)
            return result

        # Stage 2: Creative Expansion
        interpretations = expand_interpretations(packet)
        result.surviving_interpretations = interpretations
        result.stage_reached = 2

        # Gate 2→3
        if not GATE_CONDITIONS["2_to_3"](interpretations):
            result.latency_ms = int((time.time() - start) * 1000)
            return result

        # Stage 3: Codebase Contextualization
        surviving = contextualize_with_codebase(
            interpretations, packet.entities, self._codebase_files
        )
        result.surviving_interpretations = surviving
        result.stage_reached = 3

        # Gate 3→4
        if not GATE_CONDITIONS["3_to_4"](surviving):
            result.latency_ms = int((time.time() - start) * 1000)
            return result

        # Stage 4: Specification Generation
        spec = generate_spec(surviving[0], packet.entities)
        result.spec = spec
        result.stage_reached = 4

        # Stage 5: Historical Validation
        warnings, boosts = validate_with_history(spec, self._memory_findings)
        result.historical_warnings = warnings
        result.historical_boosts = boosts
        result.stage_reached = 5

        # Stage 6: Ready for injection formatting (handled by caller)
        result.stage_reached = 6

        result.latency_ms = int((time.time() - start) * 1000)
        return result
