# Integration Map: 3 Manuscript Changes

**Generated:** 2026-04-01
**Scope:** Phase 0 (bug fixes + security) + Phase 1 (3 Prompt Forge specs)

---

## Change 1: Organic Phase-Transition Detection (Spec 01)

Replaces fixed modulo cycle with convergence-gap-driven phase selection.

| File | Lines | Change | Type |
|------|-------|--------|------|
| `grpo.py:109` | `_weight_entropy()` | New: Shannon entropy for entropy guard | New function |
| `grpo.py:117-165` | `detect_phase_transition()` | New: 4-trigger organic phase detection | New function |
| `grpo.py:184-200` | `_get_sigma()` | Replaced modulo logic with `detect_phase_transition()` call | Rewritten |
| `grpo.py:203-207` | `_cap_orbit()` | New: orbit array cap at `GRPO_MAX_ORBIT_LENGTH` | New method |
| `grpo.py:209-212` | `tune_async()` | New: async wrapper with per-mode `asyncio.Lock` | New method |
| `models.py:55` | `SOSState.phase_start_iteration` | New field: tracks when current phase began | New field |
| `config.py:32` | `GRPO_MAX_ORBIT_LENGTH` | New: orbit cap constant (100) | New constant |

### Data flow

```
tune() → _get_sigma(sos) → detect_phase_transition(orbit, phase, iter, phase_start)
                           → returns "accumulate"|"disrupt"|"breakout"
                           → updates sos.current_phase, sos.phase_start_iteration
```

### Trigger priority (1 = highest)

1. Gap drop > 0.1 → breakout
2. Gap increase > 0.15 → disrupt
3. Stable |delta| < 0.03 for 3 iters → accumulate
4. Phase timeout >= GRPO_CYCLE_LENGTH → next in cycle
5. Default: stay in current phase

---

## Change 2: Extraction Threshold Degeneration Fix (Spec 02)

Prevents `extraction_threshold` weight collapse via asymmetric penalty, entropy guard, and accept-rate tracking.

| File | Lines | Change | Type |
|------|-------|--------|------|
| `grpo.py:25-91` | `normalize_weights()` | Increased iterations to `max(20, n_keys*3)` + hard-clamp safety net | Fixed |
| `grpo.py:369-399` | `_heuristic_score()` | Added 10x dismissal penalty for `insight_miner`, per-turn cap at 0.5 | Modified |
| `grpo.py:261-270` | In `tune()` | Entropy guard: bumps `extraction_threshold` +0.02 when ratio < 0.4 | New block |
| `grpo.py:299-304` | In `tune()` | Accept-rate tracking: `sos.extraction_accept_rate` | New block |
| `models.py:56` | `SOSState.extraction_accept_rate` | New field: adopted/(adopted+dismissed) | New field |

### Asymmetric penalty logic

```
insight_miner mode:
  penalty = 0.05 * len(dismissed) * 10.0
  penalty = min(0.5, penalty)    # cap per-turn
  turn_score = max(0.0, base - penalty)

all other modes:
  penalty = 0.05 * len(dismissed)
  penalty = min(0.5, penalty)
```

### Entropy guard

```
entropy = -Σ(w * log2(w))
max_entropy = log2(N)
if entropy/max_entropy < 0.4 and "extraction_threshold" in weights:
    extraction_threshold += 0.02 (capped at 0.3)
    re-normalize
```

---

## Change 3: Injection Breadth Metric (Spec 03)

Per-category breadth across sessions with fragile/learned confidence multipliers.

| File | Lines | Change | Type |
|------|-------|--------|------|
| `meta_grpo.py:20-27` | `extract_injection_category()` | New: keyword matching against weight names | New function |
| `meta_grpo.py:29-60` | `compute_category_breadth()` | New: windowed breadth computation | New function |
| `meta_grpo.py:250-264` | `get_injection_priority()` | Added `category` param + breadth multiplier | Modified |
| `state.py:390-413` | `append_session_breadth()`, `read_session_breadth()` | New: JSONL persistence for session breadth | New methods |
| `daemon.py:476-484` | Injection priority loop | Added `breadth_mult`: fragile=0.5x, learned=1.1x | Modified |
| `daemon.py:755-780` | `hook_stop()` | New: records session breadth per mode on stop | New block |
| `grpo.py:306-314` | In `tune()` | Updates `sos.category_breadth` from session history | New block |
| `models.py:57-58` | `SOSState.category_breadth`, `category_breadth_raw` | New fields | New fields |
| `config.py:34-36` | Breadth constants | `BREADTH_WINDOW=10`, `FRAGILE=0.3`, `LEARNED=0.8` | New constants |

### Persistence

```
~/.claude/state/sentinel/projects/{id}/modes/{mode}/session_breadth.jsonl

Each line:
{"session_id": "abc", "ts": "...", "injections": [
  {"category": "specificity", "adopted": true},
  {"category": "constraints", "adopted": false}
]}
```

### Breadth formula

```
breadth[cat] = count(sessions where cat adopted) / count(sessions where cat injected)

Multiplier:
  breadth < 0.3 (fragile)  → 0.5x priority
  breadth > 0.8 (learned)  → 1.1x priority
  otherwise                → 1.0x
```

### Data flow

```
hook_stop() → extract_injection_category() → append_session_breadth()
                                                      ↓
tune() → read_session_breadth() → compute_category_breadth() → sos.category_breadth
                                                      ↓
hook_user_prompt() → injection priority ranking → breadth_mult applied
```

---

## Cross-Cutting: Phase 0 Security Mitigations

These Orange Team fixes are integrated into the implementation above.

| ID | File:Line | Fix |
|----|-----------|-----|
| OT-STATE-001 | `grpo.py:25-91` | normalize_weights loop `max(20, n*3)` + hard-clamp |
| OT-STATE-002 | `grpo.py:173-212` | Per-mode `asyncio.Lock` via `tune_async()` |
| OT-STATE-003 | `grpo.py:203-207` | Orbit capped at 100 entries |
| OT-SEC-001 | `daemon.py:708` | `_is_path_in_project()` guard on `transcript_path` |
| OT-SEC-003 | `state.py:181` | `MAX_QUEUE_PER_MODE` enforced in `queue_injection()` |
| OT-SEC-005 | `state.py:164` | `injectable_text` capped at `MAX_TOKENS_PER_TURN * 4` |
| OT-EXT-001 | `extraction.py:20-22` | `_sanitize_path()` strips `\n\r\0` from f-string paths |
| OT-EXT-002 | `scoring.py:41` | ReDoS fix: `.{0,40}` replacing unbounded `.*` |
| OT-EXT-003 | `state.py:178` | Structured JSON dedup replacing substring match |
| OT-EXT-004 | `extraction.py:48-50` | `try/except ImportError` replacing bare `except` |

### Not touched (old workstream)

| ID | Status | Reason |
|----|--------|--------|
| OT-SEC-002 | Deferred | Auth middleware — old workstream territory |
| OT-SEC-004 | Deferred | Query param token — old workstream territory |
| OT-SEC-006 | Deferred | `_is_path_in_project()` definition — already exists |
| OT-SEC-000 | Deferred | Dead auth in production — requires daemon restart |
| OT-STATE-004 | Deferred | Meta-GRPO spoofing — Phase 2 scope |

---

## Per-Mode Attribution (Phase 0a Foundation)

All three specs depend on per-mode attribution, fixed in Phase 0a.

| File | Lines | Change |
|------|-------|--------|
| `models.py:75-81` | `Interaction` fields | `injections_delivered/adopted/dismissed` → `list[dict]` with `{"mode", "text"}` |
| `daemon.py:523-525` | Injection delivery | Stores `{"mode": c["mode"], "text": c["text"]}` per injection |
| `daemon.py:366-377` | Meta-GRPO stats | Filters adopted/dismissed counts per mode |
| `grpo.py:369-399` | `_heuristic_score()` | Filters by mode param, no longer `@staticmethod` |
| `scoring.py:41` | `SOFT_CORRECTION_PATTERNS` | ReDoS: `.{0,40}` replacing `.*` |
| `scoring.py:230` | `score_previous_interaction()` | Comment updated (per-mode attribution) |

---

## Migration Notes

- All new `SOSState` fields have Pydantic defaults — existing state files load cleanly
- `session_breadth.jsonl` created on first `hook_stop()` — no pre-population needed
- `Interaction` field type change (`list[str]` → `list[dict]`) is wire-compatible for new sessions; in-flight sessions will have empty lists (safe)
- No daemon restart needed until old workstream merges
