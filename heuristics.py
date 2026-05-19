"""Fast-path auto-injection heuristics for Prompt Forge, Idea Reactor, Token Economist.

These run in the daemon at wire speed (no LLM).
Only fire at high confidence (>= 0.9 by default).
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

import config

if TYPE_CHECKING:
    from models import Interaction


@dataclass
class AutoInjectResult:
    should_inject: bool
    injectable_text: str = ""
    confidence: float = 0.0
    category: str = ""
    reasoning: str = ""


# --- Action/constraint word sets for Rule 3 ---
_ACTION_WORDS = re.compile(
    r"\b(?:implement|add|create|build|write|develop|set up|configure|wire)\b",
    re.IGNORECASE,
)
_CONSTRAINT_WORDS = re.compile(
    r"\b(?:don't|do not|avoid|never|leave alone|don't touch|skip|exclude|without)\b",
    re.IGNORECASE,
)


def analyze_prompt(
    prompt: str,
    recent_files: list[str],
    strategy_weights: dict[str, float],
    confidence_threshold: float = config.AUTO_INJECT_CONFIDENCE_MIN,
) -> AutoInjectResult:
    """Analyze a user prompt for fast-path enhancement opportunities.

    Returns an AutoInjectResult. Only sets should_inject=True when
    confidence >= threshold AND the relevant strategy weight >= 0.2.
    """
    has_file_refs = bool(re.search(r'\.\w{1,4}\b', prompt))

    # Rule 1: Short prompt with no file references -> suggest recently edited files
    if (
        len(prompt) < 20
        and not has_file_refs
        and recent_files
        and strategy_weights.get("specificity", 0) >= 0.2
    ):
        files_str = ", ".join(recent_files[:3])
        return AutoInjectResult(
            should_inject=True,
            injectable_text=f"[SENTINEL:AUTO] Recently edited files: {files_str}",
            confidence=0.92,
            category="specificity",
            reasoning=f"Prompt is short ({len(prompt)} chars) with no file references",
        )

    # Rule 2: Question prompt with no anchoring (before Rule 3 general medium check)
    if (
        len(prompt) < 80
        and "?" in prompt
        and not has_file_refs
        and recent_files
        and strategy_weights.get("specificity", 0) >= 0.2
    ):
        files_str = ", ".join(recent_files[:3])
        return AutoInjectResult(
            should_inject=True,
            injectable_text=f"[SENTINEL:PROMPT_FORGE] Anchor your question: check {files_str}",
            confidence=0.90,
            category="specificity",
            reasoning="Question prompt with no file references to anchor it",
        )

    # Rule 3: Medium prompt with no file references but files were recently edited
    if (
        not has_file_refs
        and recent_files
        and 20 <= len(prompt) < 80
        and strategy_weights.get("context", 0) >= 0.2
    ):
        files_str = ", ".join(recent_files[:3])
        return AutoInjectResult(
            should_inject=True,
            injectable_text=f"[SENTINEL:AUTO] Context: recently edited {files_str}",
            confidence=0.90,
            category="context",
            reasoning="Prompt has no file references but files were recently edited",
        )

    # Rule 4: Implementation prompt missing anti-patterns/constraints
    if (
        len(prompt) > 100
        and _ACTION_WORDS.search(prompt)
        and not _CONSTRAINT_WORDS.search(prompt)
        and strategy_weights.get("anti_patterns", 0) >= 0.2
    ):
        return AutoInjectResult(
            should_inject=True,
            injectable_text=(
                "[SENTINEL:PROMPT_FORGE] Add constraints: what should NOT change? "
                "Which files to leave alone?"
            ),
            confidence=0.91,
            category="anti_patterns",
            reasoning="Implementation prompt has action words but no constraint words",
        )

    return AutoInjectResult(should_inject=False)


# --- Complexity-aware injection confidence (Task 1.5) ---

def classify_complexity(prompt: str, recent_files: list[str]) -> str:
    """Classify prompt complexity: mvp, mid, or complex."""
    token_count = len(prompt.split())
    file_count = len(set(recent_files))
    uncertainty = bool(re.search(
        r"\b(?:maybe|should I|which approach|not sure|thoughts on)\b",
        prompt, re.IGNORECASE,
    ))
    if uncertainty or file_count >= 3 or token_count > 200:
        return "complex"
    if file_count >= 2 or token_count > 50:
        return "mid"
    return "mvp"


_COMPLEXITY_MULTIPLIER = {"mvp": 1.1, "mid": 1.0, "complex": 0.8}


def modulate_confidence(base: float, complexity: str) -> float:
    """Apply complexity-based confidence scaling."""
    return min(0.99, base * _COMPLEXITY_MULTIPLIER.get(complexity, 1.0))


# --- Idea Reactor: Stuck Pattern Detection ---

def analyze_stuck_pattern(
    recent_interactions: list[Interaction],
    window: int = 5,
) -> AutoInjectResult:
    """Detect stuck patterns: 3+ corrections in the last N interactions.

    Signals the user may be going in circles and should try a different approach.
    """
    if len(recent_interactions) < 3:
        return AutoInjectResult(should_inject=False)

    recent = recent_interactions[-window:]
    correction_count = sum(1 for i in recent if i.user_correction)

    if correction_count >= 3:
        return AutoInjectResult(
            should_inject=True,
            injectable_text=(
                f"[SENTINEL:IDEA_REACTOR] {correction_count} corrections in last "
                f"{len(recent)} turns. Consider breaking the task smaller or "
                "trying a different approach."
            ),
            confidence=0.93,
            category="stuck_detection",
            reasoning=f"{correction_count}/{len(recent)} recent turns were corrections",
        )

    return AutoInjectResult(should_inject=False)


# --- Token Economist: Waste Detection ---

def analyze_token_waste(
    recent_tools: list[dict],
    threshold: int = 3,
) -> AutoInjectResult:
    """Detect token waste: same file read N+ times in recent tool calls.

    Signals the user or Claude is re-reading files unnecessarily.
    """
    if not recent_tools:
        return AutoInjectResult(should_inject=False)

    # Count Read operations per file
    read_counts: Counter[str] = Counter()
    for tool in recent_tools:
        if tool.get("tool") == "Read" and tool.get("file"):
            read_counts[tool["file"]] += 1

    # Find the worst offender
    for file_path, count in read_counts.most_common(1):
        if count >= threshold:
            filename = file_path.split("/")[-1] if "/" in file_path else file_path
            return AutoInjectResult(
                should_inject=True,
                injectable_text=(
                    f"[SENTINEL:TOKEN_ECONOMIST] File read {count}x: {filename}. "
                    "Consider caching or restructuring."
                ),
                confidence=0.92,
                category="read_efficiency",
                reasoning=f"{filename} read {count} times in recent tool calls",
            )

    return AutoInjectResult(should_inject=False)
