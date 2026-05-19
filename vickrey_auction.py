"""Vickrey auction for injection slot allocation.

SOS framing: The auction implements a constraint predicate
C_budget(π) ≡ mode_bid(π) wins in second-price auction.
By Theorem 2.11, constraintLift(S_GRPO, C_budget) preserves convergence
while allocating delivery slots to the highest-value findings.
Reputation tracking adjusts bids based on historical adoption rates,
corresponding to learned Łojasiewicz constants per mode.

Modes bid for delivery slots. Top N bids win (second-price rule).
Reputation adjusts bids: over-promisers bid lower, under-promisers bid higher.
"""
from __future__ import annotations

import json
from pathlib import Path
import config


def load_reputations(state_dir: Path) -> dict[str, float]:
    path = state_dir / "mode_reputations.json"
    if path.exists():
        try:
            return json.loads(path.read_text())
        except json.JSONDecodeError:
            pass
    return {mode: 1.0 for mode in config.MODES}


def save_reputations(state_dir: Path, reps: dict[str, float]) -> None:
    path = state_dir / "mode_reputations.json"
    path.write_text(json.dumps(reps, indent=2))


def compute_bid(confidence: float, meta_weight: float, reputation: float, curated: bool = True) -> float:
    """bid = confidence × meta_weight × reputation × curated_bonus"""
    return confidence * meta_weight * reputation * (1.2 if curated else 1.0)


def vickrey_allocate(candidates: list[dict], slots: int = 4) -> list[dict]:
    """Allocate slots via second-price auction. Winners pay (N+1)th bid."""
    if not candidates:
        return []
    sorted_bids = sorted(candidates, key=lambda c: c.get("bid", 0), reverse=True)
    winners = sorted_bids[:slots]
    clearing = sorted_bids[slots].get("bid", 0) if len(sorted_bids) > slots else 0.0
    for w in winners:
        w["clearing_price"] = round(clearing, 6)
    return winners


def update_reputation(mode: str, adopted: bool, state_dir: Path,
                      boost: float = 1.08, penalty: float = 0.88,
                      min_rep: float = 0.3, max_rep: float = 2.0) -> float:
    """Update reputation after adoption/dismissal outcome."""
    reps = load_reputations(state_dir)
    current = reps.get(mode, 1.0)
    new_rep = min(max_rep, max(min_rep, current * (boost if adopted else penalty)))
    reps[mode] = round(new_rep, 4)
    save_reputations(state_dir, reps)
    return new_rep
