# Integration Map: 3 Pending Changes

**Date:** 2026-04-01
**Specs:** SPEC_01 (Phase Transition), SPEC_02 (Threshold Fix), SPEC_03 (Breadth Metric)
**Pending injections consumed:** 14 (2 forgestream, 12 proofforge)

---

## Injection Triage

### Auto-detected (daemon heuristics) — 5 injections

| ID | Mode | Finding | Confidence | Status |
|----|------|---------|------------|--------|
| `im-auto-hot_path-3` (proofforge) | insight_miner | daemon.py read 7x in 20 events | 0.85 | STALE — session 7660359e ended 2026-03-31T23:24. Self-referential (sentinel editing sentinel). |
| `im-auto-commit_checkpoint-3` (proofforge) | insight_miner | start.sh has 6 uncommitted edits | 0.82 | STALE — session ended. Edits were committed in `9a56e66`. |
| `im-auto-commit_checkpoint-3` (forgestream) | insight_miner | enriched_synthesis.py has 5 uncommitted edits | 0.82 | UNKNOWN — check forgestream git status. |
| `ot-auto-unbounded_append-3` (proofforge) | orange_team | Unbounded .append() in memory_daemon.py | 0.85 | VALID — memory_daemon.py (opc) likely has unbounded list growth. Verify. |
| `as-auto-large-3` (proofforge) | arch_sentinel | memory_daemon.py is 506 lines | 0.65 | LOW — 506 lines barely crosses threshold. Not actionable. |
| `as-auto-large-3` (forgestream) | arch_sentinel | v0v1_unified_specification.md is 503 lines | 0.65 | INVALID — markdown spec document, not code module. Splitting defeats the "monolithic" design decision (D6). |
| `te-auto-waste-3` (proofforge) | token_economist | store_learning.py read 3x | 0.92 | STALE — session-specific waste, not recurring pattern. |

### Manuscript series (coordinated multi-mode) — 8 injections

| ID | Target Mode | Purpose | Confidence | Status |
|----|-------------|---------|------------|--------|
| `manuscript-pf-01` | prompt_forge | SPEC: organic phase-transition | 0.95 | SPEC EXISTS: `SPEC_01_ORGANIC_PHASE_TRANSITION.md` — READY |
| `manuscript-pf-02` | prompt_forge | SPEC: extraction threshold fix | 0.95 | SPEC EXISTS: `SPEC_02_EXTRACTION_THRESHOLD_FIX.md` — PARTIALLY IMPLEMENTED |
| `manuscript-pf-03` | prompt_forge | SPEC: breadth metric | 0.93 | SPEC EXISTS: `SPEC_03_INJECTION_BREADTH_METRIC.md` — READY |
| `manuscript-as-01` | arch_sentinel | Integration map for 3 changes | 0.94 | THIS DOCUMENT (you are reading it) |
| `manuscript-as-02` | arch_sentinel | Braintrust wiring ADR | 0.92 | PENDING — separate concern, not blocking 3 changes |
| `manuscript-ot-01` | orange_team | Adversarial pre-test | 0.93 | PENDING — should run BEFORE implementation |
| `manuscript-te-01` | token_economist | Cost validation (post-impl) | 0.90 | PENDING — runs AFTER implementation |
| `manuscript-coach-01` | coach | Holistic oversight (post-impl) | 0.88 | PENDING — runs AFTER implementation |

---

## CHANGE 1: Organic Phase-Transition Detection

### Primary Integration: `grpo.py`

| Location | Current Code | Change | Risk |
|----------|-------------|--------|------|
| `grpo.py:102-119` `_get_sigma()` | Fixed modulo: `sos.iteration % (3 * GRPO_CYCLE_LENGTH)` | Replace body with call to `detect_phase_transition(orbit, current_phase, iteration)`. Keep `_get_sigma` as the entry point — it returns sigma, not phase. | **HIGH** — This is the core training dynamic. Bad detector = no convergence. |
| `grpo.py:139` | `sigma = self._get_sigma(sos)` | No change needed — `_get_sigma` still returns a float sigma. The new detection logic is internal to `_get_sigma`. | Low — interface unchanged. |
| `grpo.py:150-157` | Monotone rejection path: sets `sos.convergence_gap = 1.0 - current_score` | No change needed. The gap is already set correctly. Phase detector reads from `sos.orbit`. | None. |

### New Function: `detect_phase_transition()`

```
Location: grpo.py (module-level function, above SentinelGRPO class)
Inputs:  orbit: list[float], current_phase: str, iteration: int, max_phase_length: int
Returns: str — "accumulate" | "disrupt" | "breakout"
```

### Model Changes: `models.py:39-51` (SOSState)

| Field | Type | Purpose |
|-------|------|---------|
| `phase_start_iteration: int = 0` | int | Track when current phase began (for max cap) |

NOTE: `current_phase` already exists on SOSState (line 51). `orbit` already exists (line 44). No need for `previous_convergence_gap` — compute delta from `orbit[-1]` vs `orbit[-2]`.

### Config Changes: `config.py`

New constants (no existing ones modified):
```python
GRPO_PHASE_GAP_DROP = 0.1       # gap drop > this → breakout
GRPO_PHASE_GAP_INCREASE = 0.15  # gap increase > this → disrupt
GRPO_PHASE_STABLE_DELTA = 0.03  # |delta| < this for N iterations → accumulate
GRPO_PHASE_STABLE_COUNT = 3     # consecutive stable iterations required
```

### Downstream Impact

| File:Line | Impact | Severity |
|-----------|--------|----------|
| `daemon.py:342-353` | GRPO trigger logs `after.convergence_gap`. Phases now change organically → gap trajectory will be less regular. Log format unchanged. | Info — no code change needed. |
| `meta_grpo.py:93` | Uses static `config.GRPO_SIGMA` for meta-level perturbations. Does NOT use oscillating sigma. **Not affected** — meta-GRPO has its own search dynamics. | None. |
| `autoresearch.py:108-115` | Pattern 2 "convergence_stall" checks `convergence_gap > 0.5` after 10+ iterations. Organic phases may cause gap to rise during intentional disruption → **false positive stall detection**. | **MEDIUM** — add phase-awareness: skip stall detection during "disrupt" phase. |

### Dependency Graph (Change 1)

```
config.py (new constants)
    ↓
grpo.py:detect_phase_transition() [NEW]
    ↓
grpo.py:_get_sigma() [MODIFIED — calls detect_phase_transition]
    ↓
grpo.py:tune() [UNCHANGED — calls _get_sigma]
    ↓
daemon.py:hook_user_prompt() [UNCHANGED — calls grpo.tune]
    ↓
autoresearch.py:_hypothesize() [NEEDS UPDATE — phase-aware stall detection]
```

---

## CHANGE 2: Extraction Threshold Degeneration Fix

### Status: PARTIALLY IMPLEMENTED

Already done (per SPEC_02):
- `normalize_weights()` rewritten with pin-then-redistribute
- `_check_constraints()` accepts per-weight bounds
- `config.MODE_WEIGHT_BOUNDS["insight_miner"]["extraction_threshold"] = (0.05, 0.3)` ✓ VERIFIED at config.py:93-97

Remaining work:

### Primary Integration: `grpo.py:240-258` (`_heuristic_score`)

| Location | Current Code | Change |
|----------|-------------|--------|
| `grpo.py:253-254` | `if interaction.insights_adopted: turn_score += 0.1 * len(...)` | Need to identify which MODE the adopted insight came from. Parse `[SENTINEL:MODE_NAME]` tag from adopted text. If mode == "insight_miner", multiply by extraction_threshold weight. |
| `grpo.py:255-256` | `if interaction.insights_dismissed: turn_score -= 0.05 * len(...)` | For insight_miner dismissals: penalty = `0.05 * 10 * len(...)` (10x weight). For other modes: unchanged at `0.05 * len(...)`. |

### Signal Path (verified)

```
User prompt arrives
→ daemon.py:280 hook_user_prompt()
→ daemon.py:318 score_previous_interaction(previous, req.prompt)
→ scoring.py:score_previous_interaction() [sets insights_adopted/dismissed]
→ scoring.py:233 — "dismissed = all injections if correction detected"
→ scoring.py:235 — "adopted = all injections if no correction + topic change"
→ daemon.py:335 GRPO trigger every 3 turns
→ grpo.py:tune() → _evaluate() → _heuristic_score(interactions)
→ grpo.py:253-256 — uniform ±0.1/0.05 penalty per adoption/dismissal
```

**Critical finding**: `scoring.py:233` marks ALL delivered injections as dismissed on ANY correction — not per-mode. This means a correction about an orange_team finding would also count as an insight_miner dismissal. **The 10x penalty amplifies this false positive.**

### Entropy Guard Integration: `grpo.py:tune()`

| Location | Change |
|----------|--------|
| `grpo.py:185` (after `sos.weights = normalized`) | Compute Shannon entropy: `H = -Σ(w * log2(w))`. If H < 1.0, `sos.weights["extraction_threshold"] += 0.02`. Re-normalize. |

### Model Changes: `models.py:39-51`

| Field | Type | Purpose |
|-------|------|---------|
| `extraction_accept_rate: dict[str, float] = {}` | dict | Per-mode accept rate: adopted/(adopted+dismissed). Flag degenerate when > 0.9 |

### Downstream Impact

| File:Line | Impact | Severity |
|-----------|--------|----------|
| `autoresearch.py:128-136` | Pattern 4 "weight_collapse" checks `value <= GRPO_WEIGHT_FLOOR * 1.5`. extraction_threshold floor is now 0.05 (vs global 0.05), so the threshold is the same. BUT if other modes get different floors later, Pattern 4 needs per-mode floor lookup. | **LOW** — no change needed now, but fragile. |
| `meta_grpo.py:130-153` | `_evaluate` uses aggregate adoption rate. 10x dismissal penalty in per-mode GRPO doesn't affect meta-level (different evaluator). | None. |
| `scoring.py:230-235` | **UPSTREAM ISSUE**: All-or-nothing adoption/dismissal attribution. The 10x penalty depends on per-mode attribution. Current implementation attributes to ALL modes at once. | **HIGH** — must fix attribution BEFORE applying 10x penalty. |

### Dependency Graph (Change 2)

```
scoring.py [NEEDS FIX — per-mode attribution for insights_adopted/dismissed]
    ↓
grpo.py:_heuristic_score() [MODIFIED — 10x penalty for insight_miner dismissals]
    ↓
grpo.py:tune() [MODIFIED — entropy guard after weight acceptance]
    ↓
models.py:SOSState [NEW FIELD — extraction_accept_rate]
    ↓
config.py:MODE_WEIGHT_BOUNDS [DONE — already has (0.05, 0.3)]
```

---

## CHANGE 3: Injection Temperature Breadth Metric

### Primary Integration Points

| File:Line | Change | Risk |
|-----------|--------|------|
| `models.py:39-51` (SOSState) | New field: `category_breadth: dict[str, float] = Field(default_factory=dict)` | Low — additive, doesn't break serialization. |
| `meta_grpo.py:130-153` (`_evaluate`) | Weight adoption_rate by breadth: `total += w * adoption_rate * breadth_factor`. breadth_factor: fragile(<0.3) → 0.5, normal → 1.0, learned(>0.8) → 1.1 | **MEDIUM** — changes meta-GRPO dynamics for all modes. |
| `autoresearch.py:85-137` (`_hypothesize`) | New Pattern 5: "breadth fragility" — flag categories with breadth < 0.3 | Low — additive pattern. |
| `daemon.py:460-468` | Multiply injection confidence by category breadth: `adj_conf *= breadth_factor(mode, category)` | **MEDIUM** — directly affects what users see. |

### Persistence: Cross-Session Adoption Data

**Critical gap identified**: The `Interaction` model is in-memory only. `daemon.py:369-370` clears interactions every GRPO trigger. No persistent cross-session adoption history exists.

**Data source for breadth computation**: `event_log.jsonl` — daemon.py:319-327 logs scoring events with `insights_adopted` and `insights_dismissed` per session. This survives daemon restart.

**Computation approach**:
```python
def compute_category_breadth(state: StateManager, mode: str, window: int = 10) -> dict[str, float]:
    """Parse event_log.jsonl for last `window` sessions' adoption data."""
    events = state.read_recent_events(n=500, event_types=["scoring"])
    # Group by session_id → for each session, extract adopted/dismissed categories
    # Category = parsed from [SENTINEL:MODE_NAME] tag in adopted/dismissed text
    # breadth[category] = sessions_where_adopted / sessions_where_injected
```

**Where to call**: In `grpo.py:tune()` after each GRPO cycle, OR in `meta_grpo.py:tune()` as a pre-computation step. Recommendation: compute in `meta_grpo.py:tune()` since it already runs after per-mode GRPO and has access to the state manager.

### Downstream Impact

| File:Line | Impact | Severity |
|-----------|--------|----------|
| `daemon.py:428-442` | Confidence adjustment needs breadth multiplication. Currently: `adj_conf = min(0.99, raw_conf * mode_multiplier)`. After: `adj_conf = min(0.99, raw_conf * mode_multiplier * breadth_factor)`. | **MEDIUM** — affects injection delivery rate. |
| `daemon.py:460-468` | Priority ranking: `c["priority"] = mode_weight * c["confidence"] * bonus`. Confidence already includes breadth after the above change. No double-counting needed. | None — transitive through confidence. |
| `neural_scorer.py:115-116` | Logs adoption/dismissal counts. No change needed — just data. | None. |

### Cold Start Mitigation

First 10 sessions: breadth = count/N where N=10. With count=1, breadth=0.1 → fragile → confidence *= 0.5.

**Mitigation**: Use `max(count, 3)` as denominator floor, or return 0.5 (neutral) when fewer than 3 sessions have data for a category.

### Dependency Graph (Change 3)

```
models.py:SOSState [NEW FIELD — category_breadth]
    ↓
state.py:read_recent_events() [EXISTING — used to read event_log.jsonl]
    ↓
meta_grpo.py [NEW — compute_category_breadth() + integrate into _evaluate()]
    ↓
autoresearch.py [NEW Pattern 5 — breadth fragility detection]
    ↓
daemon.py:428 [MODIFIED — confidence *= breadth_factor]
```

---

## Cross-Change Dependencies

```
         Change 1                  Change 2                  Change 3
    (Phase Transition)        (Threshold Fix)          (Breadth Metric)
           │                        │                        │
           ▼                        ▼                        ▼
      grpo.py:_get_sigma      grpo.py:_heuristic_score  meta_grpo.py:_evaluate
           │                        │                        │
           └──────── grpo.py:tune() ────────┘               │
                          │                                  │
                          ▼                                  │
              daemon.py:hook_user_prompt ◄────────────────────┘
                          │
                          ▼
              autoresearch.py:_hypothesize [ALL 3 affect this]
```

### Implementation Order (recommended)

1. **Change 1 first** (Phase Transition) — Self-contained in grpo.py. No upstream dependency on other changes. Smallest blast radius.
2. **Change 2 second** (Threshold Fix) — Depends on fixing scoring.py per-mode attribution first (blocking prerequisite). Cannot safely apply 10x penalty without per-mode attribution.
3. **Change 3 last** (Breadth Metric) — Depends on having accurate adoption data (improved by Change 2's attribution fix). Cross-session persistence adds new state that should be validated after Changes 1+2 stabilize.

### Blocking Prerequisites

| Prerequisite | Required By | Current Status |
|-------------|-------------|----------------|
| `scoring.py` per-mode attribution for insights_adopted/dismissed | Change 2 (10x penalty) | **NOT IMPLEMENTED** — scoring.py:233 attributes all injections to all modes |
| `autoresearch.py` phase-aware stall detection | Change 1 (false positive prevention) | **NOT IMPLEMENTED** — Pattern 2 doesn't check current_phase |
| Cold-start mitigation for breadth | Change 3 | **NOT IMPLEMENTED** — SPEC_03 mentions it but no guard coded |

---

## Architectural Risks (from OT pre-test injection)

| Risk | Severity | Change | Mitigation |
|------|----------|--------|------------|
| Permanent disrupt phase from noisy corrections | HIGH | 1 | Max cap (GRPO_CYCLE_LENGTH) as hard limit regardless of detector |
| Convergence gap flapping at threshold boundary | MEDIUM | 1 | Hysteresis: require gap delta to cross threshold by margin (e.g., 0.1 + 0.02 buffer) |
| Single accidental dismissal at 10x | HIGH | 2 | Cap per-turn dismissal penalty: `min(0.5, 0.05 * 10 * count)` |
| Entropy guard feedback loop | MEDIUM | 2 | Cooldown: only fire entropy guard once every 5 iterations |
| Breadth inflation (gaming by injecting everywhere) | LOW | 3 | Weight by relevance score, not just adoption binary |
| Daemon restart loses breadth state | MEDIUM | 3 | Compute from event_log.jsonl (persistent), don't cache in memory only |

---

## Files Modified Summary

| File | Change 1 | Change 2 | Change 3 | Total Touches |
|------|----------|----------|----------|---------------|
| `grpo.py` | `_get_sigma` + new function | `_heuristic_score` + entropy guard in `tune` | — | 2 |
| `models.py` | `phase_start_iteration` | `extraction_accept_rate` | `category_breadth` | 3 |
| `config.py` | 4 new constants | — (already done) | — | 1 |
| `meta_grpo.py` | — | — | `_evaluate` + `compute_category_breadth` | 1 |
| `autoresearch.py` | Phase-aware Pattern 2 | — | New Pattern 5 | 2 |
| `daemon.py` | — | — | Confidence * breadth | 1 |
| `scoring.py` | — | **Per-mode attribution** (prerequisite) | — | 1 |
