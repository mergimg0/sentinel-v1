# SPEC 01: Organic Phase-Transition Detection

**Source:** `manuscript-pf-01-phase-transition` (insight_miner, confidence 0.95)
**Target:** `grpo.py` — replace fixed modulo cycle with convergence-driven phase selection
**Status:** SPEC READY

---

## Problem

`SentinelGRPO._get_sigma()` uses a fixed modulo cycle (`iteration % (3 * GRPO_CYCLE_LENGTH)`) to rotate phases:
- accumulate (σ=0.02) → disrupt (σ=0.15) → breakout (σ=0.05)

This wastes iterations:
- Accumulating when already converged (no improvement possible at small σ)
- Disrupting when the system hasn't finished consolidating
- Fixed 10-iteration phases ignore actual convergence dynamics

## Solution

Replace fixed cycle with organic detection based on `convergence_gap` trajectory.

### Function Signature

```python
def detect_phase_transition(
    orbit: list[float],
    current_phase: str,
    iteration: int,
    max_phase_length: int = config.GRPO_CYCLE_LENGTH,
) -> str:
    """Detect organic phase transition from convergence_gap trajectory.

    Returns the phase to use: "accumulate", "disrupt", or "breakout".

    Trigger conditions (evaluated in priority order):
    1. GAP DROP >0.1 in single iteration → "breakout" (consolidate gains)
    2. GAP INCREASE >0.15 in single iteration → "disrupt" (escape regression)
    3. STABLE (|delta| < 0.03 for 3 consecutive iterations) → "accumulate"
    4. MAX CAP: if current phase has run for max_phase_length iterations,
       force transition to next phase in cycle order.
    5. DEFAULT: stay in current phase.
    """
```

### Trigger Thresholds

| Condition | Threshold | Target Phase | Rationale |
|-----------|-----------|-------------|-----------|
| Gap drop (improvement) | Δgap < -0.1 | breakout | Consolidate sudden improvement with medium σ |
| Gap increase (regression) | Δgap > +0.15 | disrupt | Large perturbations to escape local minimum |
| Stable plateau | \|Δgap\| < 0.03 for 3 iters | accumulate | Fine-tune at current optimum |
| Phase timeout | iter_in_phase >= max_phase_length | next in cycle | Safety cap, prevents phase lock |

### Implementation

```python
# In grpo.py, replace _get_sigma:

def _get_sigma(self, sos) -> float:
    """Return sigma based on organic phase detection."""
    phase = detect_phase_transition(
        orbit=sos.orbit,
        current_phase=sos.current_phase or "accumulate",
        iteration=sos.iteration,
    )
    sos.current_phase = phase
    return {
        "accumulate": config.GRPO_SIGMA_ACCUMULATE,
        "disrupt": config.GRPO_SIGMA_DISRUPT,
        "breakout": config.GRPO_SIGMA_BREAKOUT,
    }[phase]


def detect_phase_transition(
    orbit: list[float],
    current_phase: str,
    iteration: int,
    max_phase_length: int = config.GRPO_CYCLE_LENGTH,
) -> str:
    if len(orbit) < 2:
        return "accumulate"

    # Compute recent gap deltas (orbit stores evaluator scores;
    # convergence_gap = 1.0 - evaluator)
    gaps = [1.0 - v for v in orbit]
    delta = gaps[-1] - gaps[-2]

    # Trigger 1: Large improvement → breakout
    if delta < -0.1:
        return "breakout"

    # Trigger 2: Large regression → disrupt
    if delta > 0.15:
        return "disrupt"

    # Trigger 3: Stable for 3 iterations → accumulate
    if len(gaps) >= 3:
        recent_deltas = [
            abs(gaps[i] - gaps[i - 1]) for i in range(-1, -4, -1)
            if abs(i) <= len(gaps)
        ]
        if len(recent_deltas) >= 3 and all(d < 0.03 for d in recent_deltas):
            return "accumulate"

    # Trigger 4: Phase timeout
    # Track phase duration via iteration count in SOSState.
    # For this, we need a phase_start_iteration field (see Data Model below).
    # Fallback: use max_phase_length as cap on iteration modulo.
    phase_duration = iteration % max_phase_length
    if phase_duration == 0 and iteration > 0:
        cycle = ["accumulate", "disrupt", "breakout"]
        idx = cycle.index(current_phase) if current_phase in cycle else 0
        return cycle[(idx + 1) % 3]

    # Default: stay in current phase
    return current_phase
```

### Data Model Changes

Add to `SOSState` in `models.py:39-51`:

```python
phase_start_iteration: int = 0  # iteration when current phase began
```

This enables accurate phase-timeout detection without relying on modulo arithmetic.

No changes to serialization — Pydantic adds the field with its default on load.

### Integration Points

| File | Line | Change |
|------|------|--------|
| `grpo.py:102-119` | `_get_sigma()` | Replace modulo logic with `detect_phase_transition()` call |
| `grpo.py` (module level) | New function | Add `detect_phase_transition()` |
| `models.py:51` | After `current_phase` | Add `phase_start_iteration: int = 0` |
| `daemon.py` (event log) | After phase change | Log `{"type": "phase_transition", "from": old, "to": new, "trigger": reason}` |
| `config.py:30` | `GRPO_CYCLE_LENGTH` | Retain as `MAX_PHASE_LENGTH` (rename optional) |

### Logging

In `SentinelGRPO.tune()`, after `_get_sigma()` returns:

```python
if sos.current_phase != prev_phase:
    self.state_manager.log_event("phase_transition", {
        "mode": mode,
        "from_phase": prev_phase,
        "to_phase": sos.current_phase,
        "iteration": sos.iteration,
        "gap_delta": delta,
        "trigger": trigger_reason,
    })
    sos.phase_start_iteration = sos.iteration
```

### Test Cases

```python
class TestPhaseTransition:
    def test_large_improvement_triggers_breakout(self):
        # Gap drops from 0.5 to 0.3 (delta = -0.2 < -0.1)
        orbit = [0.5, 0.7]  # evaluator scores (gap = 1 - eval)
        assert detect_phase_transition(orbit, "accumulate", 5) == "breakout"

    def test_large_regression_triggers_disrupt(self):
        # Gap increases from 0.3 to 0.5 (delta = +0.2 > +0.15)
        orbit = [0.7, 0.5]
        assert detect_phase_transition(orbit, "accumulate", 5) == "disrupt"

    def test_stable_plateau_triggers_accumulate(self):
        # 3 stable iterations with |delta| < 0.03
        orbit = [0.60, 0.61, 0.62, 0.62]
        assert detect_phase_transition(orbit, "disrupt", 15) == "accumulate"

    def test_cold_start_defaults_accumulate(self):
        assert detect_phase_transition([], "accumulate", 0) == "accumulate"
        assert detect_phase_transition([0.5], "disrupt", 1) == "accumulate"

    def test_phase_timeout_forces_transition(self):
        orbit = [0.5 + 0.001 * i for i in range(12)]  # slow drift, no trigger
        result = detect_phase_transition(orbit, "accumulate", 10, max_phase_length=10)
        assert result == "disrupt"  # next in cycle

    def test_does_not_break_sos_serialization(self):
        state = SOSState(mode="test", weights={"a": 0.5, "b": 0.5})
        data = state.model_dump_json()
        restored = SOSState.model_validate_json(data)
        assert restored.phase_start_iteration == 0
```

### Risks (from OT pre-test)

| Risk | Mitigation |
|------|-----------|
| Noisy corrections force permanent disrupt | Phase timeout cap (max_phase_length) guarantees exit |
| Gap oscillates at threshold boundary (flapping) | Require 2 consecutive triggers before transitioning (debounce) |
| Race between rapid GRPO triggers | `tune()` is synchronous per mode — no race possible |

### Migration

No migration needed. Existing SOS states gain `phase_start_iteration=0` on next load.
`GRPO_CYCLE_LENGTH` remains as max cap, so fixed-cycle behavior is the worst case (not broken behavior).
