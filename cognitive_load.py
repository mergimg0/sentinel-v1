"""Cognitive load estimator — real-time quality cliff prediction.

SOS framing: Cognitive load acts as a soft constraint on the evaluator E.
When load exceeds 0.7, E(δ(π)) drops sharply (the quality cliff). This
constrains the effective basin ceiling M_B — high-load turns converge to
a lower M_B regardless of weight quality. The PID governor uses this
signal to throttle injections, implementing constraintLift(S_GRPO, C_load)
where C_load(π) ≡ cognitive_load(π) < cliff_threshold.

5 dimensions: tool count, read overload, file diversity, turn depth, tool monotony.
Cliff edge at load >= 0.7. Warn at 0.65.
"""
from __future__ import annotations
from collections import Counter


def compute_cognitive_load(recent_tools: list[dict], turn: int) -> float:
    """Estimate cognitive load [0.0, 1.0]. Cliff at ~0.7."""
    current = [t for t in recent_tools if t.get("turn") == turn]
    if not current:
        return 0.0

    n = len(current)
    files = set(t.get("file", "") for t in current if t.get("file"))
    reads = sum(1 for t in current if t.get("tool") == "Read")
    tool_types = [t.get("tool", "") for t in current]
    top_count = Counter(tool_types).most_common(1)[0][1] if tool_types else 0

    file_diversity = min(1.0, len(files) / 5.0)
    tool_count = min(1.0, n / 8.0)
    read_overload = min(1.0, max(0.0, (reads / max(n, 1) - 0.4) * 2.5))
    depth_factor = min(1.0, turn / 20.0)
    monotony = max(0.0, (top_count / max(n, 1) - 0.5) * 2) if n > 0 else 0.0

    return min(1.0, max(0.0,
        0.30 * tool_count +
        0.25 * read_overload +
        0.20 * file_diversity +
        0.15 * depth_factor +
        0.10 * monotony
    ))


def load_to_quality_estimate(load: float) -> float:
    """Estimate response quality from cognitive load. Cliff above 0.7."""
    if load < 0.6:
        return 0.75 - 0.1 * load
    elif load < 0.7:
        return 0.69 - 0.3 * (load - 0.6)
    else:
        return max(0.2, 0.66 - 1.5 * (load - 0.7))
