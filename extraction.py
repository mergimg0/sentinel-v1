"""Insight Miner daemon-side heuristics.

Detect patterns in event streams that indicate session quality issues.
Each detector runs on the full event list and returns an ExtractionResult
or None. All detectors must execute in <50ms.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Optional, NamedTuple


class ExtractionResult(NamedTuple):
    pattern: str
    confidence: float
    injectable_text: str
    subject: str = ""  # Dedup key (e.g., file path). Same subject = same detection.


def _sanitize_path(path: str) -> str:
    """Strip control characters from file paths to prevent injection."""
    return path.replace("\n", "").replace("\r", "").replace("\x00", "")


# --- Surface-level detectors (post_tool / user_prompt events) ---


def detect_hot_path(events: list[dict]) -> Optional[ExtractionResult]:
    """Same file in Read/Edit 3+ times in last 20 events."""
    recent = events[-20:]
    files = [
        e["payload"]["file"]
        for e in recent
        if e.get("event_type") == "post_tool"
        and e.get("payload", {}).get("file")
    ]
    counts = Counter(files)
    for path, n in counts.most_common(1):
        if n >= 3:
            return ExtractionResult(
                "hot_path",
                0.85,
                f"[SENTINEL:INSIGHT_MINER] {_sanitize_path(path)} read/edited {n} times "
                f"in last 20 events — consider extracting needed section",
                subject=path,
            )
    return None


def detect_session_continuity(events: list[dict]) -> Optional[ExtractionResult]:
    """User correction followed by near-identical next prompt."""
    try:
        from scoring import correction_severity
    except ImportError:
        return None

    prompts = [e for e in events if e.get("event_type") == "user_prompt"]
    if len(prompts) < 2:
        return None
    last = prompts[-1].get("payload", {}).get("prompt", "")
    prev = prompts[-2].get("payload", {}).get("prompt", "")
    if correction_severity(prev) < 0.5:
        return None
    last_tokens = set(last.lower().split())
    prev_tokens = set(prev.lower().split())
    if not last_tokens:
        return None
    overlap = len(last_tokens & prev_tokens) / len(last_tokens)
    if overlap > 0.6:
        return ExtractionResult(
            "session_continuity",
            0.80,
            "[SENTINEL:INSIGHT_MINER] Repeated correction pattern — "
            "working Claude may be missing context from earlier turns",
        )
    return None


def detect_commit_checkpoint(events: list[dict]) -> Optional[ExtractionResult]:
    """5+ Edit/Write events to same file without intervening git commit."""
    edits: Counter[str] = Counter()
    for e in events:
        event_type = e.get("event_type", "")
        payload = e.get("payload", {})

        if event_type == "post_tool":
            tool = payload.get("tool_name", "")
            if tool in ("Edit", "Write") and payload.get("file"):
                edits[payload["file"]] += 1

        elif event_type == "pre_tool":
            tool = payload.get("tool_name", "")
            tool_input = payload.get("tool_input", {})
            command = tool_input.get("command", "") if isinstance(tool_input, dict) else ""
            if tool == "Bash" and "git commit" in command:
                edits.clear()

    for path, n in edits.most_common(1):
        if n >= 5:
            return ExtractionResult(
                "commit_checkpoint",
                0.82,
                f"[SENTINEL:INSIGHT_MINER] {_sanitize_path(path)} has {n} uncommitted edits "
                f"— suggest checkpoint commit",
                subject=path,
            )
    return None


# --- Thinking block detectors (stop events) — highest-value signal ---


_UNCERTAINTY_MARKERS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"\bI'm not sure\b", r"\bthis might\b", r"\bmight not work\b",
        r"\blet me reconsider\b", r"\buncertain\b",
        r"\bnot confident\b", r"\bcould go either way\b",
        r"\brisky\b", r"\btricky\b",
    ]
]


def detect_uncertainty(events: list[dict]) -> Optional[ExtractionResult]:
    """High uncertainty in recent thinking blocks predicts upcoming corrections."""
    total_markers = 0
    for e in events[-10:]:
        if e.get("event_type") != "stop":
            continue
        thinking = e.get("payload", {}).get("thinking_preview", "")
        if not thinking:
            continue
        for pattern in _UNCERTAINTY_MARKERS:
            if pattern.search(thinking):
                total_markers += 1
    if total_markers >= 3:
        return ExtractionResult(
            "uncertainty",
            min(0.9, 0.6 + 0.05 * total_markers),
            f"[SENTINEL:INSIGHT_MINER] UNCERTAINTY — {total_markers} hedging "
            f"markers in recent thinking blocks. Working Claude may be approaching "
            f"a correction-prone path. Consider surfacing alternatives.",
            subject="uncertainty",
        )
    return None


_DECISION_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"I'll (?:go with|use|choose|pick|try)\s+(.{10,80}?)\s+because",
        r"(?:choosing|selected|going with)\s+(.{10,80}?)\s+(?:over|instead of|rather than)",
        r"The (?:best|right|correct) approach (?:is|would be)\s+(.{10,80})",
    ]
]


def detect_decision_rationale(events: list[dict]) -> Optional[ExtractionResult]:
    """Extract explicit decisions from thinking blocks for audit trail."""
    decisions: list[str] = []
    for e in events[-5:]:
        if e.get("event_type") != "stop":
            continue
        thinking = e.get("payload", {}).get("thinking_preview", "")
        if not thinking:
            continue
        for pattern in _DECISION_PATTERNS:
            matches = pattern.findall(thinking)
            decisions.extend(matches)
    if decisions:
        preview = decisions[0][:100]
        return ExtractionResult(
            "decision_rationale",
            0.75,
            f"[SENTINEL:INSIGHT_MINER] DECISION — Working Claude chose: "
            f"'{preview}'. {len(decisions)} explicit decision(s) in recent thinking.",
            subject=f"decision-{preview[:30]}",
        )
    return None


_REJECTION_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"(?:I could|could also|alternatively|another (?:approach|option|way))\s+(.{10,120}?)\s+but",
        r"(?:considered|thought about)\s+(.{10,120}?)\s+(?:but|however|instead)",
        r"(?:instead of|rather than)\s+(.{10,100})",
    ]
]


def detect_rejected_alternative(events: list[dict]) -> Optional[ExtractionResult]:
    """Surface alternatives the model rejected. Highest value after corrections.

    When the user corrects the model, the thinking block from the previous turn
    often contains the alternative the model considered and rejected. That
    rejected alternative is the #1 candidate for idea_reactor.
    """
    alternatives: list[str] = []
    for e in events[-5:]:
        if e.get("event_type") != "stop":
            continue
        thinking = e.get("payload", {}).get("thinking_preview", "")
        if not thinking:
            continue
        for pattern in _REJECTION_PATTERNS:
            matches = pattern.findall(thinking)
            alternatives.extend(matches)

    if not alternatives:
        return None

    # Only surface if there was ALSO a recent correction
    has_correction = False
    try:
        from scoring import correction_severity
        for e in events[-10:]:
            if e.get("event_type") == "user_prompt":
                prompt = e.get("payload", {}).get("prompt", "")
                if correction_severity(prompt) > 0:
                    has_correction = True
                    break
    except ImportError:
        pass

    if alternatives and has_correction:
        preview = alternatives[0][:100]
        return ExtractionResult(
            "rejected_alternative",
            0.88,
            f"[SENTINEL:INSIGHT_MINER] REJECTED ALTERNATIVE — After correction, "
            f"working Claude had previously considered: '{preview}'. "
            f"This rejected approach may be worth revisiting.",
            subject=f"rejected-{preview[:30]}",
        )
    return None


_SELF_CORRECTION_MARKERS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"\bwait,?\s+(?:that's|that is)\s+(?:wrong|incorrect|not right)",
        r"\bactually,?\s+(?:I|we|this)\s+(?:need|should|have to)",
        r"\bno,?\s+(?:I|we)\s+(?:need|should|can't|shouldn't)",
        r"\blet me (?:rethink|reconsider|start over|go back)",
        r"\bI was wrong\b",
        r"\bthat won't work\b",
    ]
]


def detect_internal_self_correction(events: list[dict]) -> Optional[ExtractionResult]:
    """Model caught its own mistake in thinking. Signals high final confidence."""
    corrections = 0
    for e in events[-5:]:
        if e.get("event_type") != "stop":
            continue
        thinking = e.get("payload", {}).get("thinking_preview", "")
        if not thinking:
            continue
        for pattern in _SELF_CORRECTION_MARKERS:
            if pattern.search(thinking):
                corrections += 1
    if corrections >= 2:
        return ExtractionResult(
            "self_correction",
            0.78,
            f"[SENTINEL:INSIGHT_MINER] SELF-CORRECTION — Working Claude caught "
            f"{corrections} internal mistakes in thinking before responding. "
            f"Final output is likely more reliable than average.",
            subject="self-correction",
        )
    return None


def detect_thinking_loop(events: list[dict]) -> Optional[ExtractionResult]:
    """Same reasoning across 3+ thinking blocks = model internally stuck."""
    thinking_texts: list[str] = []
    for e in events[-10:]:
        if e.get("event_type") != "stop":
            continue
        t = e.get("payload", {}).get("thinking_preview", "")
        if t:
            thinking_texts.append(t)

    if len(thinking_texts) < 3:
        return None

    high_overlaps = 0
    for i in range(len(thinking_texts) - 1):
        t1 = set(thinking_texts[i].lower().split())
        t2 = set(thinking_texts[i + 1].lower().split())
        if t1 and t2:
            overlap = len(t1 & t2) / max(len(t1), len(t2))
            if overlap > 0.5:
                high_overlaps += 1

    if high_overlaps >= 2:
        return ExtractionResult(
            "thinking_loop",
            0.90,
            f"[SENTINEL:INSIGHT_MINER] THINKING LOOP — {high_overlaps + 1} consecutive "
            f"thinking blocks share >50% token overlap. Working Claude is internally "
            f"circling the same reasoning. Strongest idea_reactor activation signal.",
            subject="thinking-loop",
        )
    return None


def detect_semantic_delta(events: list[dict]) -> Optional[ExtractionResult]:
    """Detect large semantic shifts between consecutive thinking blocks.

    When the working Claude's thinking topic changes dramatically between
    turns, it signals a pivot, confusion, or scope change. These are
    high-value IM extraction targets — decisions being made in thinking
    blocks that aren't visible in tool outputs.
    """
    stop_events = [e for e in events if e.get("event_type") == "stop" or e.get("payload", {}).get("thinking_preview")]
    if len(stop_events) < 2:
        return None

    STOP_WORDS = frozenset({"the", "a", "an", "is", "it", "to", "in", "on", "for", "and", "or",
                            "of", "this", "that", "be", "with", "as", "at", "by", "from", "not",
                            "but", "are", "has", "was", "were", "been", "will", "can", "should"})

    def _keywords(text: str) -> set[str]:
        words = re.findall(r'[\w./_-]+', text.lower())
        return {w for w in words if w not in STOP_WORDS and len(w) > 3}

    prev_kw: set[str] = set()
    max_delta = 0.0
    delta_pair = ("", "")

    for event in stop_events[-5:]:
        thinking = event.get("payload", {}).get("thinking_preview", "")
        if not thinking:
            continue
        kw = _keywords(thinking)
        if prev_kw and kw:
            overlap = len(prev_kw & kw) / max(len(prev_kw | kw), 1)
            delta = 1.0 - overlap
            if delta > max_delta:
                max_delta = delta
                delta_pair = (
                    ", ".join(sorted(prev_kw - kw)[:5]),
                    ", ".join(sorted(kw - prev_kw)[:5]),
                )
        prev_kw = kw

    if max_delta >= 0.7:
        return ExtractionResult(
            "semantic_delta",
            min(0.95, 0.7 + max_delta * 0.3),
            f"[SENTINEL:INSIGHT_MINER] SEMANTIC DELTA — Working Claude shifted topic dramatically "
            f"between consecutive turns (delta={max_delta:.2f}). "
            f"Lost: {delta_pair[0]}. Gained: {delta_pair[1]}. "
            f"This may indicate a pivot, scope change, or abandoned approach worth recording.",
            subject="semantic_delta",
        )
    return None


# --- Aggregator ---


def run_all(events: list[dict]) -> list[ExtractionResult]:
    """Run all extractors, return non-None results."""
    detectors = [
        # Surface-level (post_tool events)
        detect_hot_path,
        detect_session_continuity,
        detect_commit_checkpoint,
        # Thinking block analyzers (stop events) — highest value
        detect_uncertainty,
        detect_decision_rationale,
        detect_rejected_alternative,
        detect_internal_self_correction,
        detect_thinking_loop,
        detect_semantic_delta,
    ]
    return [r for d in detectors if (r := d(events)) is not None]
