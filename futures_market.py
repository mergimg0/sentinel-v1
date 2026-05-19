"""Amplification Futures Market -- prediction market for mode allocation.

Replaces meta-GRPO weight-based allocation with a market where modes
bid on expected downstream cascade amplification.

Key features:
    - Bid structure: predicted amplification * confidence / resource_cost
    - Cold-start trap breaker: minimum 1 slot per mode
    - TTL modulation: high-amplification bids get 4hr TTL
    - Mode-specific evaluators
    - Reputation tracking

Layer 4 of Vertical Cognitive Stack (VCS).
"""

from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from uuid import uuid4

from pydantic import BaseModel, Field

import config

logger = logging.getLogger("sentinel.futures_market")


# --- Bid Models ---

class CascadePrediction(BaseModel):
    """Predicted cascade amplification from a seed."""
    ir_amplification: float = 1.0
    as_validation: float = 0.5
    pf_spec_quality: float = 0.5
    total_amplification: float = 1.0


class MarketBid(BaseModel):
    """A mode's bid for cascade pipeline allocation."""
    bid_id: str = Field(default_factory=lambda: str(uuid4())[:12])
    mode: str = ""
    seed_id: str = ""
    seed_text: str = ""
    seed_chars: int = 0
    predicted_cascade: CascadePrediction = Field(default_factory=CascadePrediction)
    confidence: float = 0.0
    resource_cost: int = 0
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    # Computed
    bid_value: float = 0.0  # predicted_amplification * confidence / cost

    def compute_bid_value(self) -> float:
        """Compute bid value for ranking."""
        cost = max(self.resource_cost, 100)
        self.bid_value = (self.predicted_cascade.total_amplification *
                          self.confidence / (cost / 1000))
        return self.bid_value


class BidOutcome(BaseModel):
    """Actual outcome after cascade runs."""
    bid_id: str = ""
    actual_amplification: float = 0.0
    actual_quality: float = 0.0
    calibration_error: float = 0.0  # |predicted - actual| / predicted
    measured_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ModeReputation(BaseModel):
    """Market reputation for a mode."""
    mode: str = ""
    reputation: float = 0.5  # [0, 1]
    total_bids: int = 0
    winning_bids: int = 0
    avg_calibration: float = 0.0
    consecutive_losses: int = 0


# --- Mode-Specific Evaluators ---

MODE_EVALUATORS: dict[str, str] = {
    "insight_miner": "calibration",          # Prediction accuracy
    "idea_reactor": "amplification_ratio",   # Did spec grow seed properly?
    "arch_sentinel": "catch_rate",           # Issues found per review
    "prompt_forge": "implementation_success", # Did working terminal succeed?
    "orange_team": "vulnerability_detection", # Security findings confirmed
    "token_economist": "resource_savings",   # Tokens saved by warnings
}


def evaluate_mode_specific(mode: str, outcome: dict) -> float:
    """Mode-specific evaluation returning [0, 1] quality score."""
    evaluator = MODE_EVALUATORS.get(mode, "calibration")

    if evaluator == "calibration":
        return 1.0 - min(1.0, outcome.get("calibration_error", 1.0))
    elif evaluator == "amplification_ratio":
        ratio = outcome.get("amplification_ratio", 1.0)
        return min(1.0, ratio / 10.0)  # 10x amplification = 1.0
    elif evaluator == "catch_rate":
        return min(1.0, outcome.get("issues_found", 0) / 3.0)  # 3 issues = 1.0
    elif evaluator == "implementation_success":
        return 1.0 if outcome.get("tests_passed", False) else 0.0
    elif evaluator == "vulnerability_detection":
        return 1.0 if outcome.get("finding_confirmed", False) else 0.0
    elif evaluator == "resource_savings":
        saved = outcome.get("tokens_saved", 0)
        return min(1.0, saved / 1000.0)  # 1000 tokens saved = 1.0
    return 0.5


# --- Futures Market ---

class FuturesMarket:
    """Prediction market for mode allocation."""

    # Minimum slots per mode (cold-start trap breaker)
    MIN_SLOTS_PER_MODE = 1
    # High-amplification TTL extension threshold
    HIGH_AMPLIFICATION_THRESHOLD = 10.0
    EXTENDED_TTL_HOURS = 4
    STANDARD_TTL_HOURS = 1

    def __init__(self, state_dir: Path):
        self._state_dir = state_dir
        self._reputations: dict[str, ModeReputation] = {}
        self._bid_history_path = state_dir / "bid_history.jsonl"
        self._reputation_path = state_dir / "market_reputations.json"
        self._current_bids: list[MarketBid] = []
        self._load_reputations()

    def _load_reputations(self) -> None:
        if self._reputation_path.exists():
            try:
                data = json.loads(self._reputation_path.read_text())
                for mode, rdata in data.items():
                    self._reputations[mode] = ModeReputation.model_validate(rdata)
            except (json.JSONDecodeError, Exception):
                pass

        # Initialize missing modes
        for mode in getattr(config, "ALL_MODES", []):
            if mode not in self._reputations:
                self._reputations[mode] = ModeReputation(mode=mode, reputation=0.5)

    def _save_reputations(self) -> None:
        self._reputation_path.parent.mkdir(parents=True, exist_ok=True)
        data = {m: r.model_dump(mode="json") for m, r in self._reputations.items()}
        tmp = self._reputation_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, default=str))
        tmp.rename(self._reputation_path)

    def submit_bid(self, bid: MarketBid) -> None:
        """Submit a mode's bid for cascade allocation."""
        bid.compute_bid_value()
        self._current_bids.append(bid)

    def clear_market(self, k: int = 3) -> list[MarketBid]:
        """Clear the market: select top-K bids for cascade allocation.

        Ranking: bid_value * reputation, with minimum slot guarantees.
        """
        if not self._current_bids:
            return []

        # Compute effective bid values (bid_value * reputation)
        for bid in self._current_bids:
            rep = self._reputations.get(bid.mode, ModeReputation(reputation=0.5))
            bid.bid_value *= (0.5 + rep.reputation)  # reputation scales bid by [0.5, 1.5]

        # Sort by effective bid value
        ranked = sorted(self._current_bids, key=lambda b: b.bid_value, reverse=True)

        # Ensure minimum slots per mode
        selected: list[MarketBid] = []
        modes_represented: set[str] = set()

        # First pass: guarantee minimum slots
        for bid in ranked:
            if bid.mode not in modes_represented and len(selected) < k + len(self._reputations):
                selected.append(bid)
                modes_represented.add(bid.mode)

        # Second pass: fill remaining slots with highest-value bids
        for bid in ranked:
            if bid not in selected and len(selected) < k + self.MIN_SLOTS_PER_MODE * len(self._reputations):
                selected.append(bid)

        # Final sort
        selected.sort(key=lambda b: b.bid_value, reverse=True)

        # Log bids
        self._log_bids(selected)
        self._current_bids = []

        logger.info("Market cleared: %d bids selected from %d modes",
                     len(selected), len(modes_represented))
        return selected[:k + len(self._reputations)]

    def record_outcome(self, bid_id: str, outcome: BidOutcome) -> None:
        """Record actual outcome and update reputation."""
        # Find the bid's mode from history
        mode = self._find_bid_mode(bid_id)
        if not mode:
            return

        rep = self._reputations.setdefault(mode, ModeReputation(mode=mode))
        rep.total_bids += 1

        # Update calibration
        alpha = 0.1
        rep.avg_calibration += alpha * (outcome.calibration_error - rep.avg_calibration)

        # Update reputation based on calibration
        if outcome.calibration_error < 0.3:
            rep.reputation = min(1.0, rep.reputation + 0.05)
            rep.winning_bids += 1
            rep.consecutive_losses = 0
        else:
            rep.reputation = max(0.1, rep.reputation - 0.03)
            rep.consecutive_losses += 1

        # Mode-specific evaluation
        mode_score = evaluate_mode_specific(mode, {
            "calibration_error": outcome.calibration_error,
            "amplification_ratio": outcome.actual_amplification,
        })
        rep.reputation = min(1.0, rep.reputation * 0.9 + mode_score * 0.1)

        self._save_reputations()

    def get_ttl_hours(self, bid: MarketBid) -> int:
        """Get TTL for a bid based on predicted amplification."""
        if bid.predicted_cascade.total_amplification >= self.HIGH_AMPLIFICATION_THRESHOLD:
            return self.EXTENDED_TTL_HOURS
        return self.STANDARD_TTL_HOURS

    def get_reputations(self) -> dict[str, ModeReputation]:
        return dict(self._reputations)

    def _log_bids(self, bids: list[MarketBid]) -> None:
        self._bid_history_path.parent.mkdir(parents=True, exist_ok=True)
        with self._bid_history_path.open("a") as f:
            for bid in bids:
                f.write(bid.model_dump_json() + "\n")

    def _find_bid_mode(self, bid_id: str) -> Optional[str]:
        """Find mode for a bid from history."""
        if not self._bid_history_path.exists():
            return None
        for line in reversed(self._bid_history_path.read_text().strip().split("\n")[-100:]):
            try:
                data = json.loads(line)
                if data.get("bid_id") == bid_id:
                    return data.get("mode")
            except json.JSONDecodeError:
                continue
        return None

    def stats(self) -> dict:
        return {
            "modes_tracked": len(self._reputations),
            "avg_reputation": sum(r.reputation for r in self._reputations.values()) / max(len(self._reputations), 1),
            "total_bids_cleared": sum(r.total_bids for r in self._reputations.values()),
        }
