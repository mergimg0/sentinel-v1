"""Outcome detection for GRPO scoring.

Retroactively scores previous interactions based on the current prompt.
Produces both binary signals (correction, completion) and a continuous
response_quality score [0.0, 1.0] for GRPO optimization.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from models import Interaction

# --- Correction Detection (severity-aware) ---

# Severe corrections — user is clearly unhappy
HARD_CORRECTION_PATTERNS = [
    r"\bwrong\b",
    r"\bundo\b",
    r"\brevert\b",
    r"\byou misunderstood\b",
    r"\bthat'?s not (?:what|right|correct)\b",
    r"\bno[,] (?:not|wrong|stop)\b",
    r"\bstart over\b",
    r"\bcompletely wrong\b",
]

# Mild corrections — user is redirecting, not angry
SOFT_CORRECTION_PATTERNS = [
    r"(?<!\w)no[,.\s!]",
    r"\bnot that\b",
    r"\binstead\b",
    r"\bi said\b",
    r"\bi meant\b",
    r"\bstop doing\b",
    r"\bdon'?t do\b",
    r"\btry again\b",
    r"\bnot quite\b",
    r"\balmost\b.{0,40}\bbut\b",
]

_HARD_RE = [re.compile(p, re.IGNORECASE) for p in HARD_CORRECTION_PATTERNS]
_SOFT_RE = [re.compile(p, re.IGNORECASE) for p in SOFT_CORRECTION_PATTERNS]


def correction_severity(prompt: str) -> float:
    """Return correction severity: 0.0 (none), 0.5 (mild), 1.0 (hard)."""
    if any(r.search(prompt) for r in _HARD_RE):
        return 1.0
    if any(r.search(prompt) for r in _SOFT_RE):
        return 0.5
    return 0.0


def detect_user_correction(current_prompt: str) -> bool:
    """Check if the current prompt contains any correction language."""
    return correction_severity(current_prompt) > 0.0


# --- Completion Detection ---

COMPLETION_PATTERNS = [
    r"\bdone\b",
    r"\bnext\b",
    r"\bmoving on\b",
    r"\blooks good\b",
    r"\bperfect\b",
    r"\bcommit\b",
    r"\bship it\b",
    r"\blgtm\b",
    r"\bapproved\b",
    r"\bmerge\b",
    r"\bpush\b",
    r"\blet'?s move\b",
    r"\bnow let'?s\b",
    r"\bsomething (?:completely )?different\b",
]

# Enthusiastic completion — extra positive signal
ENTHUSIASTIC_PATTERNS = [
    r"\bperfect\b",
    r"\bexcellent\b",
    r"\bamazing\b",
    r"\bbrilliant\b",
    r"\blove (?:it|this|that)\b",
    r"\bexactly\b",
    r"\bspot on\b",
    r"\bnailed it\b",
]

_COMPLETION_RE = [re.compile(p, re.IGNORECASE) for p in COMPLETION_PATTERNS]
_ENTHUSIASTIC_RE = [re.compile(p, re.IGNORECASE) for p in ENTHUSIASTIC_PATTERNS]


def detect_explicit_completion(prompt: str) -> bool:
    """Check if the prompt explicitly signals task completion."""
    return any(r.search(prompt) for r in _COMPLETION_RE)


def detect_enthusiastic_completion(prompt: str) -> bool:
    """Check if the prompt signals enthusiastic approval."""
    return any(r.search(prompt) for r in _ENTHUSIASTIC_RE)


# --- Topic Change Detection ---

_STOPWORDS = {
    "the", "a", "an", "is", "it", "to", "in", "on", "for", "and", "or",
    "of", "this", "that", "i", "me", "my", "can", "you", "please", "do",
    "be", "now", "also", "then", "just", "here", "there", "what", "how",
    "run", "check", "look", "add", "fix", "make", "get", "set", "use",
}


def topic_continuity(previous_prompt: str, current_prompt: str) -> float:
    """Return topic continuity as a float [0.0, 1.0].

    0.0 = completely different topic
    1.0 = same topic (high word overlap)
    """
    prev_words = set(previous_prompt.lower().split()) - _STOPWORDS
    curr_words = set(current_prompt.lower().split()) - _STOPWORDS

    if not prev_words or not curr_words:
        return 0.5  # can't determine

    overlap = len(prev_words & curr_words) / max(len(prev_words), len(curr_words))
    return overlap


def detect_topic_change(previous_prompt: str, current_prompt: str) -> bool:
    """Detect if the user has moved to a new topic."""
    if detect_explicit_completion(current_prompt):
        return True
    return topic_continuity(previous_prompt, current_prompt) < 0.2


# --- Continuous Quality Scoring ---

def _tool_diversity_score(tools: list[str]) -> float:
    """Score tool diversity: high diversity = productive, low = stuck.

    Returns a delta to add to the base score.
    """
    if not tools:
        return 0.0
    unique = len(set(tools))
    total = len(tools)
    if total == 0:
        return 0.0
    ratio = unique / min(total, 10)  # cap denominator to avoid penalizing long turns
    if unique >= 3:
        return 0.1  # diverse tool use = productive
    elif total >= 4 and unique == 1:
        return -0.1  # same tool repeated 4+ times = stuck or wasteful
    return 0.0


def _time_delta_score(prev_ts: str, current_ts: str) -> float:
    """Score based on time between prompts.

    Returns a delta to add to the base score.
    """
    if not prev_ts or not current_ts:
        return 0.0
    try:
        from datetime import datetime, timezone
        # Parse ISO timestamps
        t1 = datetime.fromisoformat(prev_ts.replace("Z", "+00:00"))
        t2 = datetime.fromisoformat(current_ts.replace("Z", "+00:00"))
        delta_s = (t2 - t1).total_seconds()
        if delta_s < 3:
            return -0.05  # very fast = likely correction
        elif 10 < delta_s < 60:
            return 0.05  # moderate = satisfied, moving forward
        # > 120s = ambiguous (deep thinking or stepped away), no signal
    except Exception:
        pass
    return 0.0


def compute_response_quality(
    previous: Interaction,
    current_prompt: str,
    current_ts: str = "",
) -> float:
    """Compute a continuous response quality score [0.0, 1.0].

    Combines multiple signals:
    - Correction severity (hard=0.0, soft=0.3, none=0.7)
    - Topic continuity gradient
    - Prompt length delta (short follow-up = likely satisfied)
    - Enthusiastic completion bonus
    - Injection adoption/dismissal
    - Tool diversity (Phase 0.2)
    - Time-to-next-prompt (Phase 0.2)
    - Edit success rate (Phase 0.2)
    - Prompt complexity delta (Phase 0.2)
    """
    score = 0.5  # neutral baseline

    # Signal 1: Correction severity (strongest negative signal)
    sev = correction_severity(current_prompt)
    if sev >= 1.0:
        score -= 0.4  # hard correction → 0.1
    elif sev >= 0.5:
        score -= 0.2  # soft correction → 0.3

    # Signal 2: Enthusiastic completion (strongest positive signal)
    if detect_enthusiastic_completion(current_prompt):
        score += 0.4  # enthusiastic → 0.9

    # Signal 3: Topic change without correction = task completed normally
    elif detect_topic_change(previous.user_prompt, current_prompt) and sev == 0.0:
        score += 0.2  # completed → 0.7

    # Signal 4: Topic continuity gradient
    # High continuity + no correction = engaged, partial positive
    continuity = topic_continuity(previous.user_prompt, current_prompt)
    if sev == 0.0 and continuity > 0.3:
        score += 0.1 * continuity  # up to +0.1

    # Signal 5: Prompt length delta
    # Short follow-up after long prompt = likely satisfied
    if previous.user_prompt and current_prompt:
        prev_len = len(previous.user_prompt)
        curr_len = len(current_prompt)
        if prev_len > 50 and curr_len < 30 and sev == 0.0:
            score += 0.05  # concise follow-up = satisfied

    # Signal 6: Injection outcomes
    if previous.injections_delivered:
        if sev > 0:
            score -= 0.1  # correction after injection = injection hurt
        elif detect_topic_change(previous.user_prompt, current_prompt):
            score += 0.1  # completed after injection = injection helped

    # Signal 7: Tool diversity (Phase 0.2)
    score += _tool_diversity_score(previous.tools_used)

    # Signal 8: Time-to-next-prompt (Phase 0.2)
    score += _time_delta_score(previous.turn_ts, current_ts)

    # Signal 9: Edit success rate (Phase 0.2)
    # If previous turn included Edit/Write and no correction → edit was good
    if previous.tools_used and sev == 0.0:
        had_edit = any(t in ("Edit", "Write") for t in previous.tools_used)
        if had_edit:
            score += 0.1

    # Signal 10: Prompt complexity delta (Phase 0.2)
    # Current prompt significantly shorter + no correction = user got what they needed
    if previous.user_prompt and current_prompt and sev == 0.0:
        if len(current_prompt) < len(previous.user_prompt) * 0.4 and len(current_prompt) < 100:
            score += 0.05

    return max(0.0, min(1.0, score))


# --- Main Scoring Function ---

def score_previous_interaction(
    previous: Interaction,
    current_prompt: str,
    current_ts: str = "",
) -> Interaction:
    """Retroactively score the previous interaction.

    Populates:
    - user_correction (bool)
    - task_completed (bool)
    - response_quality (float 0.0-1.0) — ALWAYS set
    - insights_adopted / insights_dismissed (from injection tracking)
    """
    # ForgeStream interactions should not be scored by turn-level heuristics
    if getattr(previous, "source_system", "hooks") not in ("hooks", "autonomous"):
        previous.response_quality = 0.5  # neutral — scored by meeting E(π) instead
        return previous
    # Autonomous interactions arrive pre-scored — don't override their quality
    if getattr(previous, "source_system", "hooks") == "autonomous":
        return previous

    # Re-send detection — if prompts are >80% similar, treat as re-send not correction
    similarity = topic_continuity(previous.user_prompt, current_prompt)
    if similarity > 0.8:
        previous.user_correction = False
        previous.task_completed = False
        previous.response_quality = 0.5  # neutral
        return previous

    # Long prompts: only check first 200 chars for correction language
    correction_text = current_prompt[:200] if current_prompt and len(current_prompt) > 200 else (current_prompt or "")
    previous.user_correction = detect_user_correction(correction_text)

    if not previous.user_correction:
        previous.task_completed = detect_topic_change(
            previous.user_prompt, current_prompt
        )

    # Always compute continuous quality score (with Phase 0.2 enrichments)
    previous.response_quality = compute_response_quality(
        previous, current_prompt, current_ts=current_ts
    )

    # S9: Thinking efficiency GRPO signal — penalize long thinking blocks
    thinking_block_length = getattr(previous, "thinking_block_length", 0) or 0
    if thinking_block_length > 0:
        try:
            from thinking_tripwire import thinking_efficiency_signal
            import config as _cfg
            efficiency = thinking_efficiency_signal(thinking_block_length)
            weight = getattr(_cfg, "THINKING_EFFICIENCY_WEIGHT", 0.15)
            previous.response_quality *= (1.0 - weight * (1.0 - efficiency))
        except Exception:
            pass  # Tripwire signal is advisory

    # Track injection outcomes (per-mode attribution)
    # Compound injection attribution: expand compound members into individual entries
    if previous.injections_delivered:
        expanded = []
        for inj in previous.injections_delivered:
            if inj.get("compound") and inj.get("compound_modes"):
                for member_mode in inj["compound_modes"]:
                    expanded.append({
                        **inj,
                        "mode": member_mode,
                        "compound": True,
                        "primary_mode": inj.get("mode", ""),
                    })
            else:
                expanded.append(inj)

        if previous.user_correction:
            # Filter dismissals by topic relevance to correction text.
            # topic_continuity (line 118) does bag-of-words overlap.
            # Crude but monotonically better than broadcast-all.
            correction_text = current_prompt[:200] if current_prompt else ""
            if correction_text:
                previous.insights_dismissed = [
                    inj for inj in expanded
                    if topic_continuity(inj.get("text", ""), correction_text) > 0.15
                ]
                # Fallback: if no injection matched, attribute to last-delivered
                # (recency = most likely trigger)
                if not previous.insights_dismissed and expanded:
                    previous.insights_dismissed = [expanded[-1]]
            else:
                previous.insights_dismissed = expanded  # no correction text, fall back to old behavior
        elif previous.task_completed:
            previous.insights_adopted = expanded
        elif current_prompt:
            # Fix B — topic-continuity adoption signal. If neither correction
            # nor task-completed fired but the user's next prompt continues the
            # same topic as the delivered injection (≥0.30 token overlap), count
            # it as soft engagement. Without this, only file-edit-style and
            # task-completion-style adoptions attribute training signal, and
            # 10/11 modes (concept-driven, not file-driven) record nothing.
            soft_adopted = []
            for inj in expanded:
                inj_text = inj.get("text", "")
                if not inj_text:
                    continue
                overlap = topic_continuity(inj_text, current_prompt)
                if overlap >= 0.30:
                    soft_adopted.append({
                        **inj,
                        "signal": "topic_continuity",
                        "overlap": round(overlap, 3),
                    })
            if soft_adopted:
                previous.insights_adopted = soft_adopted

    return previous


def attribute_meeting_quality(
    interactions: dict[str, list],
    deliveries_file: Path,
    e_meso: float,
    cutoff_hours: float = 2.0,
    state_dir: Path | None = None,
) -> int:
    """Attribute meeting quality as delayed reward to recent injections.

    OT E1/PV1 ADDITIVE MODEL: Flat attribution ALWAYS runs as baseline.
    Causal chains provide ADDITIVE bonus (up to +0.15 × chain_strength,
    where chain_strength ∈ [0, 1]) on top, never replace.
    S_new = S_flat + S_chain_bonus >= S_flat = S_old. Monotone. ∎

    Returns the number of credited deliveries.
    """
    if e_meso <= 0.5:
        return 0

    base_signal = 0.3 * ((e_meso - 0.5) / 0.5)  # [0.0, 0.3]

    if not deliveries_file.exists():
        return 0

    import json
    recent_deliveries = []
    for line in deliveries_file.read_text().splitlines()[-50:]:
        try:
            recent_deliveries.append(json.loads(line))
        except json.JSONDecodeError:
            continue

    from datetime import datetime, timezone
    cutoff = datetime.now(timezone.utc).timestamp() - (cutoff_hours * 3600)
    credited: set[str] = set()
    flat_credit_count = 0

    # ALWAYS apply flat attribution (guaranteed baseline — OT E1)
    for delivery in recent_deliveries:
        delivered_at = delivery.get("delivered_at", "")
        try:
            dt = datetime.fromisoformat(delivered_at)
            if dt.timestamp() <= cutoff:
                continue
            mode = delivery.get("mode", "")
            if not mode:
                continue
            injection_id = delivery.get("insight_id", "")
            dedup_key = f"{mode}:{injection_id}"
            if dedup_key in credited:
                continue
            credited.add(dedup_key)

            for session_ints in interactions.values():
                if not session_ints:
                    continue
                latest = session_ints[-1]
                latest.insights_adopted.append({
                    "mode": mode,
                    "injection_id": injection_id,
                    "explicit": False,
                    "origin_mode": mode,
                    "source": "forgestream_meeting_quality",
                    "e_meso": e_meso,
                    "signal": round(base_signal, 4),
                })
                flat_credit_count += 1
        except (ValueError, TypeError):
            continue

    # ADDITIONALLY apply causal chain bonus (never replaces, only adds — OT E1)
    chain_credit_count = 0
    try:
        if state_dir:
            from causal_chains import CausalChainTracker
            tracker = CausalChainTracker(state_dir)
            chains = tracker.attribute_cross_timescale(e_meso)
            for chain in chains:
                chain_bonus = 0.15 * chain["chain_strength"]
                mode = chain.get("mode", "")
                if not mode:
                    continue
                for session_ints in interactions.values():
                    if not session_ints:
                        continue
                    latest = session_ints[-1]
                    latest.insights_adopted.append({
                        "mode": mode,
                        "injection_id": chain["injection_id"],
                        "explicit": False,
                        "origin_mode": mode,
                        "source": "forgestream_causal_chain",
                        "e_meso": e_meso,
                        "signal": round(chain_bonus, 4),
                        "chain_path": chain.get("chain_path", ""),
                    })
                    chain_credit_count += 1
    except Exception:
        pass  # Tracker failure never blocks flat attribution (OT EH1)

    return flat_credit_count + chain_credit_count


def is_mode_terminal(cwd: str) -> bool:
    """Check if the request comes from a mode terminal (not the working session).

    Learning mode: /terminals/teacher is the learner's interactive session,
    NOT a mode terminal. Without this bypass, the entire learning pipeline
    (trigger touches, GRPO, spaced repetition, @mode) silently short-circuits.
    """
    if "/terminals/teacher" in cwd:
        return False
    return ".claude/sentinel/modes/" in cwd or "/terminals/" in cwd
