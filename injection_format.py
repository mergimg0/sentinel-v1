"""Synthesized Injection Format v2 -- structured [SENTINEL] format with actionable suggestions.

Replaces raw text injections with a structured format:
    [SENTINEL] {one-sentence finding}
      -> {suggestion 1} (2-8 words)
      -> {suggestion 2} (2-8 words)
      -> {suggestion 3} (optional)
      Source: {mode(s)} | Confidence: {0.XX} | Q: {0.XX}

Section 5 of SPEC_SENTINEL_V3_ARCHITECTURE.md
"""

from __future__ import annotations

import re
from typing import Optional

from pydantic import BaseModel, Field


class ActionableSuggestion(BaseModel):
    """A single actionable suggestion derived from a finding."""
    text: str                # 2-8 words, actionable
    suggestion_type: str     # "command" | "file_reference" | "conceptual"
    priority: int = 1        # 1 = highest


class InjectionV2(BaseModel):
    """Synthesized injection with actionable suggestions."""
    finding: str             # 1-sentence finding
    suggestions: list[ActionableSuggestion] = Field(default_factory=list)
    source_modes: list[str] = Field(default_factory=list)
    confidence: float = 0.0
    q_value: float = 0.0

    def format(self) -> str:
        """Render as injection text for additionalContext delivery."""
        lines = [f"[SENTINEL] {self.finding}"]
        for s in self.suggestions[:3]:
            lines.append(f"  -> {s.text}")
        lines.append(f"  Source: {', '.join(self.source_modes)} | "
                     f"Confidence: {self.confidence:.2f} | Q: {self.q_value:.2f}")
        return "\n".join(lines)

    @classmethod
    def from_raw(cls, text: str, mode: str, confidence: float = 0.0,
                 q_value: float = 0.0) -> "InjectionV2":
        """Create from raw injection text (backward compatibility)."""
        # Strip existing [SENTINEL:...] prefix if present
        finding = re.sub(r"^\[SENTINEL[^\]]*\]\s*", "", text).strip()
        # Take first sentence as finding
        sentences = re.split(r"[.!?]\s+", finding)
        first_sentence = (sentences[0] + ".") if sentences else finding
        if len(first_sentence) > 200:
            first_sentence = first_sentence[:197] + "..."

        suggestions = generate_suggestions(text)

        return cls(
            finding=first_sentence,
            suggestions=suggestions,
            source_modes=[mode],
            confidence=confidence,
            q_value=q_value,
        )


# Anti-patterns for suggestion generation
SUGGESTION_ANTI_PATTERNS = [
    "consider refactoring",
    "review the code",
    "fix the bug",
    "look into this",
    "be careful with",
    "think about",
    "make sure to",
    "don't forget",
    "check if",
]

# File:line reference pattern
FILE_LINE_PATTERN = re.compile(r"([a-zA-Z_][\w./]*\.\w+):(\d+)")

# Command patterns (starts with common CLI verbs)
COMMAND_PATTERNS = re.compile(
    r"(run|check|test|grep|read|add|remove|rename|move|update|install)\s+\S+",
    re.IGNORECASE,
)


def generate_suggestions(
    synthesized_text: str,
    recent_tool_calls: Optional[list[str]] = None,
) -> list[ActionableSuggestion]:
    """Generate 1-3 actionable suggestions from synthesized text.

    Rules:
    - 2-8 words each
    - Deduplicated against recent_tool_calls
    - Priority: commands > file references > conceptual
    - Reject any matching SUGGESTION_ANTI_PATTERNS
    """
    recent = set(recent_tool_calls or [])
    suggestions: list[ActionableSuggestion] = []

    # Extract file:line references
    for match in FILE_LINE_PATTERN.finditer(synthesized_text):
        file_ref = f"{match.group(1)}:{match.group(2)}"
        text = f"Read {file_ref}"
        if text not in recent and len(suggestions) < 3:
            suggestions.append(ActionableSuggestion(
                text=text,
                suggestion_type="file_reference",
                priority=2,
            ))

    # Extract command patterns
    for match in COMMAND_PATTERNS.finditer(synthesized_text):
        cmd = match.group(0)
        words = cmd.split()
        if 2 <= len(words) <= 8 and cmd.lower() not in recent:
            if not _matches_anti_pattern(cmd) and len(suggestions) < 3:
                suggestions.append(ActionableSuggestion(
                    text=cmd,
                    suggestion_type="command",
                    priority=1,
                ))

    # Extract conceptual suggestions from short sentences
    if len(suggestions) < 3:
        sentences = re.split(r"[.!?]\s+", synthesized_text)
        for sentence in sentences:
            words = sentence.strip().split()
            if 2 <= len(words) <= 8 and not _matches_anti_pattern(sentence):
                if sentence.strip() not in recent and len(suggestions) < 3:
                    suggestions.append(ActionableSuggestion(
                        text=sentence.strip(),
                        suggestion_type="conceptual",
                        priority=3,
                    ))

    # Sort by priority (commands first, then file refs, then conceptual)
    suggestions.sort(key=lambda s: s.priority)
    return suggestions[:3]


def _matches_anti_pattern(text: str) -> bool:
    """Check if suggestion text matches any anti-pattern."""
    lower = text.lower()
    return any(ap in lower for ap in SUGGESTION_ANTI_PATTERNS)
