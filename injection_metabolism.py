"""Injection metabolism — measure and optimize the observation tax.

SOS framing: The metabolic ceiling is a constraint predicate
C_tax(π) ≡ observation_tax(π) ≤ ceiling(turn). By Theorem 2.11,
constraintLift(S_GRPO, C_tax) preserves convergence while bounding
the fraction of session tokens consumed by injections. The ceiling
decreases over session lifetime (0.30 → 0.20 → 0.10), tightening
the constraint as the session matures — a monotone constraint
sequence that remains valid under Constraint Lifting.
"""
from __future__ import annotations

import config
from state import StateManager


def compute_metabolic_state(state: StateManager, interactions: list) -> dict:
    """Compute metabolic health of the injection system."""
    total_delivered = sum(len(inj.get("text", "")) for i in interactions for inj in (i.injections_delivered or []))
    total_adopted = sum(len(a.get("text", "")) for i in interactions for a in (i.insights_adopted or []))
    from state_metrics import compute_session_token_estimate
    session_tokens = compute_session_token_estimate(state)

    tax = (total_delivered / 4) / max(session_tokens, 1)  # chars ≈ 4 tokens
    efficiency = total_adopted / max(total_delivered, 1)
    net_value = efficiency * (1 - tax)

    turn = state._turn_count
    ceiling = 0.30 if turn <= 5 else (0.20 if turn <= 15 else 0.10)

    return {
        "tax": round(tax, 4),
        "efficiency": round(efficiency, 4),
        "net_value": round(net_value, 4),
        "ceiling": ceiling,
        "turn": turn,
        "recommendation": (
            "throttle" if tax > ceiling else
            "boost" if tax < ceiling * 0.3 and efficiency > 0.5 else
            "homeostatic"
        ),
    }
