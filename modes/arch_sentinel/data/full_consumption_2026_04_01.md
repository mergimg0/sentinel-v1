# Arch Sentinel — Full Consumption Report
**Date:** 2026-04-01
**Events consumed:** 1,059 (proofforge-079c4a arch_sentinel queue)
**Daemon state:** healthy, port 9100, PID 25525, 3 projects registered

---

## I. COUPLING MATRIX

### File-Level Fan-Out (345 total call edges)

```
daemon.py ──→ config.py          (22 edges)
          ──→ models.py          (10)
          ──→ meta_grpo.py       ( 8)
          ──→ heuristics.py      ( 6)
          ──→ scoring.py         ( 5)
          ──→ arch_sentinel_heu. ( 4)
          ──→ autoresearch.py    ( 4)
          ──→ state.py           ( 2)
          ──→ extraction.py      ( 2)
          ──→ grpo.py            ( 2)
          ──→ adversarial.py     ( 2)
          ──→ neural_scorer.py   ( 1)
                                  ───
                            TOTAL: 68 outbound edges to 12 modules
```

**Instability Index** (Efferent / (Afferent + Efferent)):

| Module | Instability | Role |
|--------|-------------|------|
| daemon.py | 1.00 | God object — maximally unstable, any downstream change propagates here |
| config.py | 0.04 | Pure config — maximally stable |
| models.py | 0.00 | Pure data — maximally stable |
| state.py | 0.20 | Stable — depended on by daemon, barely depends on anything |
| grpo.py | 0.43 | **Balanced but fragile** — bidirectional coupling with meta_grpo |
| scoring.py | 0.00 | Pure logic — no outbound deps (except internal) |
| meta_grpo.py | 0.20 | Mostly stable — grpo imports from it, it imports from grpo |

### Circular Dependency

```
grpo.py:308   →  from meta_grpo import compute_category_breadth  (LAZY)
meta_grpo.py:2  →  from grpo import normalize_weights, generate_perturbations  (TOP-LEVEL)
```

The lazy import avoids load-time failure but creates a hidden runtime dependency. Type checkers cannot catch signature drift.

---

## II. CALL GRAPH — Critical Path

### hook_user_prompt() — Every User Prompt

```
hook_user_prompt()                              [daemon.py:279]
  ├── is_mode_terminal(cwd)                     [scoring.py]
  ├── resolve_project(cwd)                      [daemon.py → config.match_project]
  ├── SentinelEvent → state.route_event()       [fanout to 7 mode queues]
  ├── state.update_context()                    [in-memory context tracking]
  ├── state.update_signal()                     [session signal file]
  ├── score_previous_interaction()              [scoring.py — retroactive]
  │     ├── correction_severity()
  │     ├── detect_topic_change()
  │     └── compute_response_quality()
  ├── [EVERY 3 TURNS — GRPO TRIGGER]
  │     ├── grpo.tune() × 6 modes              [10 perturbations each = 60 evaluations]
  │     │     ├── detect_phase_transition()     [organic phase detection]
  │     │     ├── _weight_entropy()             [entropy guard]
  │     │     └── compute_category_breadth()    [cross-session breadth]
  │     └── MetaGRPO.tune()                     [meta-level optimization]
  ├── _confidence_stage()                       [cold/warming/converged]
  ├── analyze_prompt()                          [heuristics.py]
  ├── analyze_stuck_pattern()                   [heuristics.py]
  ├── read_pending_injections()                 [state.py]
  ├── [INJECTION RANKING]
  │     ├── load_meta_weights()
  │     ├── extract_injection_category() × N    [meta_grpo.py]
  │     ├── load_sos() × 2N                     [!! double-read per candidate]
  │     └── detect_interference()
  └── log_event() × multiple
```

**FINDING: SYNCHRONOUS GRPO IN HOOK TIMEOUT**

Every 3 turns, `hook_user_prompt()` runs 6 GRPO cycles (60 perturbation evaluations) + 1 meta-GRPO cycle (10 evaluations) SYNCHRONOUSLY inside a 5-second HTTP hook timeout. This is the single highest latency risk in the system.

### hook_post_tool() — Every Tool Use

```
hook_post_tool()                                [daemon.py]
  ├── resolve_project(cwd)
  ├── SentinelEvent → state.route_event()
  ├── state.update_file_cache()                 [LRU for arch sentinel]
  ├── extraction.run_all(events)
  │     ├── detect_hot_path()
  │     ├── detect_session_continuity()
  │     └── detect_commit_checkpoint()
  ├── detect_large_module()                     [arch_sentinel_heuristics]
  ├── detect_circular_import()                  [arch_sentinel_heuristics]
  ├── analyze_code_change()                     [adversarial.py]
  └── analyze_token_waste()                     [heuristics.py]
```

---

## III. MUTATION MAP

### Mutation Density by File

| Module | File I/O | In-Memory | Total | Highest-Risk Mutation |
|--------|----------|-----------|-------|-----------------------|
| state.py | 28 | 24 | **52** | `_ensure_dirs()` — 14 mkdir/chmod on startup |
| daemon.py | 6 | 16 | **22** | `interactions.clear()` — drops GRPO training data |
| grpo.py | 0 | 17 | **17** | `sos.*` mutations across 5 exit paths without rollback |
| neural_scorer.py | 0 | 12 | **12** | `circuit_breaker.state` transitions |
| meta_grpo.py | 4 | 5 | **9** | `meta_weights.json` atomic write |
| autoresearch.py | 0 | 8 | **8** | `cycle_count` (cosmetic) |

### SOSState Mutation Without Rollback (grpo.py)

```python
sos = load_sos(mode)           # Load from disk

_get_sigma(sos)                # MUTATES sos.current_phase, sos.phase_start_iteration
                                # ↑ These mutations happen BEFORE any tune logic

[5 different exit paths]       # Each path MUTATES sos.orbit, sos.iteration, etc.

save_sos(sos)                  # Persist — IF this fails, ALL mutations above are lost
                                # Next load gets the PREVIOUS save state
                                # But _get_sigma already mutated phase → phase detection
                                # will re-trigger on next call (harmless but noisy)
```

### _turn_count Never Resets

`state._turn_count` increments on every `user_prompt` event and never resets:
- `daemon.py:_confidence_stage()` uses `turns < 10` for cold stage
- After 10 lifetime turns (not per-session), cold stage is permanently exited
- After 50 turns + convergence, aggressive mode is permanent

This means a long-running daemon that has processed 50+ prompts will ALWAYS be in aggressive confidence mode, even for new projects or sessions.

---

## IV. RE-READ HOTPATH

### All-Time File Read Frequency (proofforge-079c4a, 702 events)

| File | Reads | Edits | R/E Ratio | Token Waste Estimate |
|------|-------|-------|-----------|---------------------|
| **daemon.py** | **56** | **26** | **2.2x** | **~15,000 tokens** (30 understanding-reads × 500 tok) |
| main.rs | 24 | 19 | 1.3x | ~2,500 tokens |
| train_server.py | 19 | 24 | 0.8x | Low (write-heavy) |
| grpo.py | 14 | 20 | 0.7x | Low (write-heavy) |
| training_dynamics_summary.json | 11 | 0 | inf | ~5,500 tokens (pure reference) |
| start.sh | 10 | 12 | 0.8x | Low |
| state.py | 9 | 7 | 1.3x | ~1,000 tokens |
| STUB2_PROMPT.md | 7 | 0 | inf | ~3,500 tokens (pure reference) |
| recall_learnings.py | 6 | 2 | 3.0x | ~2,000 tokens |

### Confirmed Hotpath in Implementation Burst (2026-04-01 00:42-00:46)

daemon.py was read **6 times in 4 seconds** at 00:42:39-00:42:41. This is the model losing context after each partial read and re-reading to orient. The file is 529 lines — just over the threshold where models start losing mid-file context.

### daemon.py Double load_sos in Injection Ranking

```python
# daemon.py:483-484 — INSIDE A LOOP OVER CANDIDATES
cat = extract_injection_category(c["text"], state.load_sos(c["mode"]).weights)     # Read 1
breadth_val = state.load_sos(c["mode"]).category_breadth.get(cat, 0.5) if cat else 0.5  # Read 2
```

Each `load_sos()` reads `sos_state.json` from disk. For 4 candidates across 3 modes: up to 8 JSON file reads, when a single per-mode cache would suffice.

---

## V. GRPO STATE — Arch Sentinel Position

### Current Weights (proofforge-079c4a)

| Weight | Value | Delta from Default |
|--------|-------|--------------------|
| coherence | 0.185 | +0.005 (slightly up from 0.18) |
| separation_of_concerns | 0.177 | -0.003 |
| dependency_hygiene | 0.157 | -0.003 |
| api_consistency | 0.158 | -0.002 |
| debt_detection | 0.162 | +0.002 |
| spec_conformance | 0.160 | 0.000 |

**Interpretation**: Weights are nearly uniform (range: 0.028). GRPO has barely differentiated them after 30 iterations. The orbit oscillates between 0.50 and 0.82 without convergence — the evaluator score bounces rather than climbing.

### Orbit Analysis

```
Orbit (30 entries, last 10):
  0.569 → 0.503 → 0.669 → 0.503 → 0.503 → 0.503 → 0.503 → 0.503 → 0.503 → 0.512
```

The last 8 values cluster around 0.503 (essentially the default neutral score). This is a **flat orbit** — the system has no improvement signal. The organic phase detector correctly labels this "accumulate" because the delta is consistently < 0.03.

**Root cause**: Arch sentinel's evaluation depends on `_heuristic_score()` which uses `insights_adopted` and `insights_dismissed`. With meta-weight 0.104 (lowest), arch_sentinel injections are deprioritized in ranking → fewer delivered → fewer adopted/dismissed → no GRPO signal → weights don't improve → meta-weight stays low. **Feedback loop: low meta-weight → low delivery → low signal → low meta-weight.**

### Meta-Weight Position

| Mode | Meta-Weight | Rank |
|------|-------------|------|
| insight_miner | 0.232 | 1st |
| prompt_forge | 0.211 | 2nd |
| orange_team | 0.185 | 3rd |
| idea_reactor | 0.161 | 4th |
| token_economist | 0.107 | 5th |
| **arch_sentinel** | **0.104** | **6th (LAST)** |

### Breadth Metric Status

```
extraction_accept_rate: N/A
category_breadth: {}
category_breadth_raw: {}
```

The breadth metric is **not populating**. Despite the implementation existing (grpo.py:306-315), the `read_session_breadth(mode)` call at grpo.py:309 returns empty because no session breadth data has been written to `session_breadth.jsonl`. The write path (`append_session_breadth` in state.py:390-394) is never called.

**Root cause**: `append_session_breadth()` is defined but never called from anywhere in the codebase. The breadth computation has a write side (state.py:390) and a read side (state.py:396), but no caller connects the two. The `tune()` function reads breadth data (grpo.py:309) but nothing writes it.

---

## VI. QUEUE CONSISTENCY BUG

```
consume endpoint: consumed=0, total_available=0  (cursor caught up)
queue endpoint:   unconsumed=906                  (total_lines - ?)
```

**Finding**: The `/queue/arch_sentinel` endpoint uses `state.queue_depth(mode)` which counts ALL lines in `events.jsonl` regardless of cursor. The `/consume/arch_sentinel` endpoint uses `state.read_events_since(mode, cursor)` which only returns events after the cursor. These two counting mechanisms disagree.

The `unconsumed` field in the queue response does NOT actually reflect unconsumed events — it reflects total file size minus some offset. When the cursor has consumed everything, queue still reports 906 "unconsumed."

**Impact**: The auto-consumption loop in start.sh (lines 239-240) checks `PENDING=$(... .get('unconsumed',0))` and triggers consumption when `PENDING > SENTINEL_MIN_EVENTS`. With this bug, the loop will ALWAYS trigger consumption on arch_sentinel's 906 phantom "unconsumed" events, spawning repeated no-op `claude --continue` calls.

---

## VII. FINDINGS SUMMARY

### Critical (blocks correctness)

| ID | Finding | Location | Impact |
|----|---------|----------|--------|
| **F1** | GRPO trigger is synchronous inside 5s hook timeout | daemon.py:335-367 | Hook timeout on GRPO turns → lost events |
| **F2** | `append_session_breadth()` never called — breadth metric dead code | state.py:390 (defined) vs nowhere (called) | Breadth multiplier always 0.5 (neutral) — entire SPEC_03 is non-functional |
| **F3** | Queue unconsumed count disagrees with cursor — phantom events | daemon.py queue endpoint vs state.queue_depth | Auto-consumption loop fires on phantom events |

### Warning (degrades performance)

| ID | Finding | Location | Impact |
|----|---------|----------|--------|
| **F4** | Double `load_sos()` per injection candidate in ranking loop | daemon.py:483-484 | Up to 8 redundant JSON reads per prompt |
| **F5** | `_turn_count` never resets — permanent aggressive confidence | daemon.py `_confidence_stage()` | Cold-stage protection lost after 10 lifetime turns |
| **F6** | Arch sentinel meta-weight feedback loop (0.104, last place) | meta_grpo → injection ranking → delivery → GRPO signal | Self-reinforcing deprioritization |
| **F7** | scoring.py all-or-nothing attribution | scoring.py:231-235 | False positives in adoption/dismissal data for ALL modes |
| **F8** | daemon.py 529 lines — re-read 56× across sessions | event history | ~15,000 tokens wasted on understanding-reads |

### Info (tech debt)

| ID | Finding | Location | Impact |
|----|---------|----------|--------|
| **F9** | grpo ↔ meta_grpo circular dependency (lazy import) | grpo.py:308 | Signature changes undetectable by type checker |
| **F10** | SOSState mutated by `_get_sigma()` before tune logic | grpo.py:184-195 | Phase detection can re-trigger if save fails |
| **F11** | Context library has only 1 entry for arch_sentinel | L4 query | Insufficient learning accumulation |

---

## VIII. POST-SPLIT CORRECTIONS

**The daemon was split TODAY (2026-04-01) into 4 files.** Several findings from sections I-VII were based on the pre-split `daemon.py` (529 lines). Corrections:

### Corrected Module Layout

| File | Lines | Role |
|------|-------|------|
| daemon.py | 226 | App factory, lifespan, auth middleware, CLI entry |
| daemon_hooks.py | 599 | Hook handlers (user_prompt, pre_tool, post_tool, stop) |
| daemon_api.py | 655 | REST API endpoints (/grpo, /consume, /inject, etc.) |
| daemon_state.py | 111 | Shared state: DaemonState class |
| coordination_dag.py | 281 | Multi-mode task routing DAG (NEW) |
| meta_autoresearch.py | 235 | Meta-level research evaluation (NEW) |

### Finding Corrections

| Finding | Original Status | Corrected Status |
|---------|----------------|-----------------|
| **F1 (sync GRPO)** | CRITICAL | **PARTIALLY FIXED** — `grpo.tune_async()` exists (grpo.py:209) with per-mode locking. daemon.py:172 uses it for final GRPO. But daemon_hooks.py likely still calls sync `tune()` on the hot path — verify. |
| **F2 (breadth dead code)** | CRITICAL | **WRONG — WIRED** — `append_session_breadth()` is called at daemon_hooks.py:593 inside hook_stop(). The breadth metric IS functional. |
| **F4 (double load_sos)** | WARNING | **LIKELY STILL PRESENT** — daemon_hooks.py inherited this from the pre-split daemon. Verify at daemon_hooks.py ~line 484. |
| **F8 (daemon.py 529 lines)** | WARNING | **FIXED** — daemon.py is now 226 lines. BUT daemon_hooks.py (599) and daemon_api.py (655) both exceed the 500-line threshold. The split moved complexity but didn't fully reduce it. |

### New Findings From Split

| ID | Finding | Location | Impact |
|----|---------|----------|--------|
| **F12** | daemon_hooks.py (599 lines) exceeds 500-line threshold | daemon_hooks.py | Candidate for further split: extract injection ranking into daemon_injection.py |
| **F13** | daemon_api.py (655 lines) — largest file in codebase | daemon_api.py | Candidate for split by domain: grpo_api.py, consume_api.py, context_api.py |
| **F14** | Two new modules: coordination_dag.py (281), meta_autoresearch.py (235) | New files | Verify they're tested and integrated. Neither appeared in the pre-split call graph. |
| **F15** | Auth middleware exempts `/hook/` paths from token check | daemon.py:183 | Hooks use `?_token=` query param for auth. But the middleware exempts ALL `/hook/` paths — a request without `?_token=` would pass through. Verify hook-level auth is enforced in daemon_hooks.py. |

### Revised Coupling After Split

daemon.py now has **low fan-out** (imports: config, AutoResearchLoop, CoordinationDAG, DaemonState, daemon_hooks, daemon_api, MetaAutoResearch, models). The god-object coupling is distributed:
- **daemon_hooks.py** inherits the high fan-out (scoring, heuristics, GRPO, meta_grpo, extraction, adversarial, arch_sentinel_heuristics)
- **daemon_api.py** inherits the state management coupling (state, config, models)

The split improves **readability** but doesn't reduce **logical coupling** — hook_user_prompt still runs the full pipeline synchronously.

---

## IX. RECOMMENDED ACTIONS (Priority Order)

1. **Verify F1** — Check if daemon_hooks.py:hook_user_prompt uses `tune_async()` or sync `tune()` on the GRPO trigger. If sync, move to background task.

2. **Fix F3** — Queue consistency: `/queue/arch_sentinel` reports 906 "unconsumed" when cursor is caught up. Fix `queue_depth` to use cursor-based counting.

3. **Fix F4** — SOS cache in injection ranking: Load each mode's SOS once before the candidate loop in daemon_hooks.py.

4. **Fix F5** — `_turn_count` reset: Reset on session stop or use per-session count.

5. **Fix F6** — Bootstrap arch_sentinel meta-weight: Implement meta-weight floor (0.12 per mode) or cold-start bonus for under-represented modes.

6. **Fix F12/F13** — Further split daemon_hooks.py (extract injection ranking) and daemon_api.py (split by domain).

7. **Verify F15** — Confirm hook-level auth is enforced inside daemon_hooks.py, not just at middleware level.
