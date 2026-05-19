"""Green Contract -- graduated quality levels for Sentinel injections.

Maps CC's GreenContract 4-tier model to injection quality:

  Level 0: PROPOSED      -- Injection queued, no validation
  Level 1: CONFIDENCE    -- Confidence >= threshold for mode
  Level 2: CROSS_MODE    -- Validated by a second mode (cascade)
  Level 3: ADOPTED       -- Adopted by working session
  Level 4: GRADUATED     -- Context library entry with tags ["adopted", "verified"]

Each level adds trust. The injection pipeline uses green level
to modulate priority, noise budget allocation, and delivery timing.

Mapping to CC's green_contract.rs:
  CC TargetedTests -> CONFIDENCE  (mode-specific confidence met)
  CC Package       -> CROSS_MODE  (another mode validated)
  CC Workspace     -> ADOPTED     (working session adopted)
  CC MergeReady    -> GRADUATED   (entered context library)
"""

from __future__ import annotations

from enum import IntEnum


class GreenLevel(IntEnum):
    """Graduated injection quality levels."""
    PROPOSED = 0       # Queued, awaiting validation
    CONFIDENCE = 1     # Meets mode-specific confidence threshold
    CROSS_MODE = 2     # Validated by cascade to another mode
    ADOPTED = 3        # Working session adopted the injection
    GRADUATED = 4      # Entered context library as verified learning


# Confidence thresholds per mode for Level 1
MODE_CONFIDENCE_THRESHOLDS: dict[str, float] = {
    "prompt_forge": 0.80,
    "orange_team": 0.85,
    "insight_miner": 0.70,
    "idea_reactor": 0.65,
    "arch_sentinel": 0.80,
    "token_economist": 0.75,
}

# Priority multiplier per green level
LEVEL_PRIORITY_MULTIPLIER: dict[GreenLevel, float] = {
    GreenLevel.PROPOSED: 1.0,
    GreenLevel.CONFIDENCE: 1.2,
    GreenLevel.CROSS_MODE: 1.5,
    GreenLevel.ADOPTED: 1.8,     # Proven useful -- boost strongly
    GreenLevel.GRADUATED: 0.5,   # Already in context lib -- low urgency
}


def assess_green_level(injection: dict, context_library_ids: set[str],
                       adopted_ids: set[str]) -> GreenLevel:
    """Assess the green level of a pending injection.

    Args:
        injection: The injection dict from pending_injections.jsonl
        context_library_ids: Set of insight_ids in context libraries
        adopted_ids: Set of insight_ids that were adopted

    Returns:
        The highest GreenLevel this injection has achieved.
    """
    iid = injection.get("insight_id", "")
    mode = injection.get("mode", "prompt_forge")
    confidence = injection.get("confidence", 0.0)
    parent_id = injection.get("parent_id", "")
    origin_mode = injection.get("origin_mode", "")

    # Level 4: GRADUATED
    if iid in context_library_ids:
        return GreenLevel.GRADUATED

    # Level 3: ADOPTED
    if iid in adopted_ids:
        return GreenLevel.ADOPTED

    # Level 2: CROSS_MODE
    if parent_id and origin_mode and origin_mode != mode:
        threshold = MODE_CONFIDENCE_THRESHOLDS.get(mode, 0.80)
        if confidence >= threshold:
            return GreenLevel.CROSS_MODE

    # Level 1: CONFIDENCE
    threshold = MODE_CONFIDENCE_THRESHOLDS.get(mode, 0.80)
    if confidence >= threshold:
        return GreenLevel.CONFIDENCE

    # Level 0: PROPOSED
    return GreenLevel.PROPOSED


def green_priority_multiplier(level: GreenLevel) -> float:
    """Get the priority multiplier for a green level."""
    return LEVEL_PRIORITY_MULTIPLIER.get(level, 1.0)
