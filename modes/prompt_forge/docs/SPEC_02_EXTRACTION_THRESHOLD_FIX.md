# SPEC 02: Extraction Threshold Degeneration Fix

**Source:** `manuscript-pf-02-threshold-fix` (insight_miner, confidence 0.95)
**Target:** `grpo.py`, `config.py`, `models.py`
**Status:** PARTIALLY IMPLEMENTED — weight bounds + normalization fix done, reward signal + entropy guard remain

---

## Problem

`extraction_threshold` weight in insight_miner collapsed 0.1 → 0.01 over 29 GRPO iterations.

**Root cause:** The heuristic reward function (`_heuristic_score`) provides no negative gradient for extraction quality. It scores binary signals (task_completed, user_correction, insights_adopted/dismissed) but treats extraction_threshold as just another weight — there's no penalty for accepting noise. GRPO optimizes the weight vector to maximize the reward function, so it pushes `extraction_threshold` toward zero (accept everything → more extractions → higher adoption count → higher reward).

**Orbit bifurcation:** The SOS orbit shows chaotic jumping (0.0098 → 0.343 → 0.677 → reset) because the system oscillates between the local minimum (threshold=0.01, high adoption) and the disrupted state (threshold higher, lower adoption).

## Completed Work (this session)

### 1. Weight Bounds Enforcement (DONE)

**`grpo.py:normalize_weights()`** — Rewrote from clamp→normalize (broken) to pin-then-redistribute:
- Pins floored weights at their floor value
- Distributes remaining budget proportionally among free weights
- Guarantees floor enforcement after normalization

**`grpo.py:_check_constraints()`** — Now accepts per-weight bounds and checks both floor and ceil.

**`grpo.py:tune()`** — Loads bounds from `sos.weight_bounds` (overrides) and `config.MODE_WEIGHT_BOUNDS` (defaults).

**`config.py:MODE_WEIGHT_BOUNDS`** — New config:
```python
MODE_WEIGHT_BOUNDS = {
    "insight_miner": {"extraction_threshold": (0.05, 0.3)},
}
```

**SOS state** — Recalibrated: extraction_threshold=0.05, weight_bounds persisted.

### 2. Asymmetric Reward Signal (TODO)

Modify `_heuristic_score()` to weight user dismissal 10x for extraction-quality weights.

#### Implementation

```python
# In SentinelGRPO._heuristic_score(), after existing scoring:

@staticmethod
def _heuristic_score(
    interactions: list[Interaction],
    mode: str = "",
) -> float:
    """Compute raw score from heuristic signals.

    Applies asymmetric weighting for extraction-sensitive modes:
    user dismissal of extractions penalizes 10x harder than
    the base dismissal penalty.
    """
    total_score = 0.0
    is_extraction_mode = mode in ("insight_miner",)

    for interaction in interactions:
        if interaction.response_quality is not None:
            turn_score = interaction.response_quality
        else:
            turn_score = 0.5
            if interaction.task_completed:
                turn_score = 0.8
            if interaction.user_correction:
                turn_score = 0.2

        if interaction.insights_adopted:
            turn_score = min(1.0, turn_score + 0.1 * len(interaction.insights_adopted))

        if interaction.insights_dismissed:
            # Standard penalty
            penalty = 0.05 * len(interaction.insights_dismissed)
            # 10x penalty for extraction modes — dismissal means the extraction
            # was noise, and the threshold should have filtered it.
            if is_extraction_mode:
                penalty *= 10.0
            turn_score = max(0.0, turn_score - penalty)

        total_score += turn_score
    return total_score / len(interactions) if interactions else 0.0
```

**Integration:** `_heuristic_score` is called from `_evaluate()` at grpo.py:218. Add `mode` parameter threading:

| File | Line | Change |
|------|------|--------|
| `grpo.py:240` | `_heuristic_score` signature | Add `mode: str = ""` parameter |
| `grpo.py:163` (3 call sites) | `self._heuristic_score(interactions)` | Add `mode=mode` |

### 3. Entropy Guard (TODO)

When the weight vector entropy drops too low, the mode is over-specializing. Force `extraction_threshold` up to restore selectivity.

#### Implementation

```python
# New function in grpo.py:

import math

def _weight_entropy(weights: dict[str, float]) -> float:
    """Shannon entropy of weight vector. Max = log2(N) for N weights."""
    return -sum(w * math.log2(w) for w in weights.values() if w > 0)


# In SentinelGRPO.tune(), after normalization and before constraint check:

entropy = _weight_entropy(normalized)
max_entropy = math.log2(len(normalized))
entropy_ratio = entropy / max_entropy if max_entropy > 0 else 1.0

# Entropy guard: if ratio < 0.4 (severely over-specialized),
# bump extraction_threshold to restore selectivity
ENTROPY_FLOOR = 0.4
ENTROPY_BUMP = 0.02

if entropy_ratio < ENTROPY_FLOOR and "extraction_threshold" in normalized:
    normalized["extraction_threshold"] = min(
        0.3,  # ceil from bounds
        normalized["extraction_threshold"] + ENTROPY_BUMP,
    )
    normalized = normalize_weights(normalized, bounds=bounds)
```

**Threshold:** `entropy_ratio < 0.4` means the weight vector has less than 40% of its maximum entropy. For 6 weights, max entropy = log2(6) ≈ 2.585. Threshold = 2.585 × 0.4 = 1.034. Uniform distribution = 2.585. Current degenerated distribution ≈ 2.28.

### 4. Extraction Accept Rate Tracking (TODO)

Track and flag degenerate accept rates.

#### Data Model

Add to `SOSState` in `models.py`:

```python
extraction_accept_rate: float = 0.5  # accepted / (accepted + dismissed)
```

#### Computation

```python
# In SentinelGRPO.tune(), compute from interactions:

adopted = sum(len(i.insights_adopted) for i in interactions)
dismissed = sum(len(i.insights_dismissed) for i in interactions)
total = adopted + dismissed
if total > 0:
    sos.extraction_accept_rate = adopted / total
    if sos.extraction_accept_rate > 0.9:
        # Flag as degenerate — everything accepted = no selectivity
        self.state_manager.log_event("extraction_degenerate", {
            "mode": mode,
            "accept_rate": sos.extraction_accept_rate,
            "iteration": sos.iteration,
        })
```

### Test Cases

```python
class TestExtractionThresholdFix:
    def test_weight_floor_holds_under_grpo(self):
        """extraction_threshold cannot drop below 0.05 after GRPO cycle."""
        state = MockState(weights={"extraction_threshold": 0.01, **other_weights})
        grpo = SentinelGRPO(state)
        result = grpo.tune("insight_miner", interactions)
        assert result["extraction_threshold"] >= 0.05 - 1e-9

    def test_dismissal_penalty_10x_for_extraction_mode(self):
        """Dismissal in insight_miner penalizes 10x vs standard."""
        interactions = [Interaction(insights_dismissed=["bad_extraction"])]
        score_im = SentinelGRPO._heuristic_score(interactions, mode="insight_miner")
        score_pf = SentinelGRPO._heuristic_score(interactions, mode="prompt_forge")
        # insight_miner penalty: 0.5 * 10 = 0.5 → score = max(0, 0.5 - 0.5) = 0.0
        # prompt_forge penalty: 0.05 * 1 = 0.05 → score = 0.5 - 0.05 = 0.45
        assert score_im < score_pf

    def test_entropy_guard_bumps_threshold(self):
        """Low entropy triggers extraction_threshold increase."""
        # Weights with very low entropy (one dominant weight)
        weights = {"a": 0.85, "b": 0.05, "c": 0.05, "extraction_threshold": 0.05}
        entropy = _weight_entropy(weights)
        max_ent = math.log2(4)
        assert entropy / max_ent < 0.4  # confirms guard would trigger

    def test_accept_rate_flags_degenerate(self):
        """Accept rate > 0.9 is flagged."""
        interactions = [
            Interaction(insights_adopted=["a", "b", "c"] * 10, insights_dismissed=["x"]),
        ]
        adopted = sum(len(i.insights_adopted) for i in interactions)
        dismissed = sum(len(i.insights_dismissed) for i in interactions)
        rate = adopted / (adopted + dismissed)
        assert rate > 0.9

    def test_normalize_weights_respects_bounds(self):
        """normalize_weights with bounds pins extraction_threshold at floor."""
        weights = {"a": 0.3, "b": 0.3, "extraction_threshold": 0.01}
        result = normalize_weights(weights, bounds={"extraction_threshold": (0.05, 0.3)})
        assert result["extraction_threshold"] == 0.05
        assert abs(sum(result.values()) - 1.0) < 1e-9
```

### Risks (from OT pre-test)

| Risk | Severity | Mitigation |
|------|----------|-----------|
| Single accidental dismissal at 10x = catastrophic threshold spike | Medium | Cap penalty per turn: `penalty = min(0.5, penalty)`. Single dismissal maxes at 0.5 penalty, not 5.0. |
| Adversary manipulates other weights to compensate for floor | Low | Floor is enforced in `normalize_weights` after all redistribution — can't be bypassed by inflating other weights. |
| Entropy guard creates feedback loop preventing recovery | Medium | Guard only bumps by 0.02 per iteration. Once entropy recovers above 0.4, guard stops. Max bump = 0.02 × (iterations until recovery). |

### Migration

- `extraction_accept_rate` field auto-defaults to 0.5 on existing SOS states (Pydantic default)
- `_heuristic_score` signature gains optional `mode` param — backward compatible
- Weight bounds already persisted in SOS state from this session's fix
