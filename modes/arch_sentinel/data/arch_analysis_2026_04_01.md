# Arch Sentinel Deep Analysis — 2026-04-01

Coupling matrix, call graph, mutation map, re-read hotpath. All derived from `tldr calls`, AST parsing, and event queue analysis (1,060 events across 3 projects).

---

## 1. COUPLING MATRIX

### daemon.py is a god object

| Target Module | Edge Count | Top Callers |
|--------------|-----------|-------------|
| config.py | 22 | inject, resolve_project, _resolve_state_for_query, consumption_scheduler, hydrate_context |
| models.py | 10 | hook_user_prompt(Interaction), hook_pre_tool(SentinelEvent), hook_post_tool(Insight), inject(Insight) |
| meta_grpo.py | 8 | hook_stop(extract_injection_category), hook_user_prompt(MetaGRPO, extract_injection_category) |
| heuristics.py | 6 | hook_post_tool(analyze_token_waste), hook_user_prompt(analyze_prompt, analyze_stuck_pattern) |
| scoring.py | 5 | hook_user_prompt(is_mode_terminal, score_previous_interaction) |
| arch_sentinel_heuristics.py | 4 | hook_post_tool(detect_large_module, detect_circular_import) |
| autoresearch.py | 4 | lifespan(AutoResearchLoop), autoresearch_loop, run_autoresearch |
| state.py | 2 | create_app(StateManager), get_or_create_project(StateManager) |
| extraction.py | 2 | hook_post_tool(run_all) |
| grpo.py | 2 | create_app(SentinelGRPO), get_or_create_project(SentinelGRPO) |
| adversarial.py | 2 | hook_post_tool(analyze_code_change) |
| neural_scorer.py | 1 | create_app(NeuralScorer) |

**Total: 68 outbound edges to 12 modules.**

### Afferent vs Efferent Coupling

| Module | Afferent (depended on) | Efferent (depends on) | Instability |
|--------|----------------------|----------------------|-------------|
| daemon.py | 0 (top-level) | 68 | 1.00 (maximally unstable) |
| config.py | 26 | 1 | 0.04 (stable) |
| models.py | 14 | 0 | 0.00 (maximally stable) |
| state.py | 4 | 1 | 0.20 (stable) |
| scoring.py | 6 | 0 | 0.00 (stable) |
| grpo.py | 4 | 3 | 0.43 (balanced) |
| meta_grpo.py | 8 | 2 | 0.20 (stable) |
| heuristics.py | 6 | 0 | 0.00 (stable) |
| extraction.py | 2 | 1 | 0.33 (balanced) |

**Verdict**: daemon.py violates the Stable Dependencies Principle — it is the most unstable module (instability=1.0) AND the most coupled. Any change to any heuristic module propagates through daemon.py's `hook_user_prompt()`. The god-object pattern is structural: the FastAPI factory function (`create_app`) necessarily wires everything. But `hook_user_prompt()` alone imports from 8 modules.

### Circular Dependency: grpo ↔ meta_grpo

```
grpo.py:tune()
  → grpo.py:309: from meta_grpo import compute_category_breadth  (lazy import)

meta_grpo.py:tune()
  → meta_grpo.py:135: grpo.generate_perturbations (top-level import)
  → meta_grpo.py:156: grpo.normalize_weights (top-level import)
```

**Severity**: WARNING. The grpo → meta_grpo direction uses a lazy import (`from meta_grpo import compute_category_breadth` inside the function body at line 308), which avoids the circular import at module load time. But it creates a runtime dependency cycle. If meta_grpo.py changes its `compute_category_breadth` signature, grpo.py breaks silently (no import-time check).

---

## 2. CALL GRAPH — Critical Paths

### hook_user_prompt() — The Monolith

This single endpoint executes the entire analysis pipeline per user prompt:

```
hook_user_prompt()
  ├── scoring.is_mode_terminal()          # gate: skip mode terminals
  ├── resolve_project()
  │     └── config.match_project()
  │           └── config.project_id()
  ├── SentinelEvent() → state.route_event()    # event fanout to all 7 modes
  ├── state.update_context()
  ├── state.update_signal()
  ├── scoring.score_previous_interaction()     # retroactive scoring
  │     ├── scoring.correction_severity()
  │     ├── scoring.detect_topic_change()
  │     ├── scoring.compute_response_quality()
  │     └── [sets insights_adopted/dismissed]
  ├── Interaction() → interactions[sid].append()
  ├── [every 3 turns] GRPO trigger:
  │     ├── grpo.tune(mode, all_ints) × 6 modes
  │     │     ├── _get_sigma() → detect_phase_transition()
  │     │     ├── generate_perturbations()
  │     │     ├── _evaluate() → _heuristic_score()
  │     │     ├── normalize_weights()
  │     │     ├── _weight_entropy()           [entropy guard]
  │     │     ├── _check_constraints()
  │     │     └── compute_category_breadth()  [breadth metric]
  │     └── MetaGRPO.tune(meta_stats)
  │           ├── generate_perturbations()
  │           ├── normalize_weights()
  │           └── detect_interference()
  ├── _confidence_stage()
  ├── heuristics.analyze_prompt()
  ├── heuristics.analyze_stuck_pattern()
  ├── state.read_pending_injections()
  ├── MetaGRPO.load_meta_weights()
  ├── extract_injection_category() × N candidates
  ├── state.load_sos() × N candidates      [breadth lookup]
  ├── MetaGRPO.detect_interference()
  └── log_event() × multiple
```

**Every 3 turns, this endpoint runs 6 GRPO cycles + 1 meta-GRPO cycle synchronously.** Each GRPO cycle generates 10 perturbations and evaluates each against all interactions. This is O(6 × 10 × |interactions|) per GRPO trigger.

### hook_post_tool() — Secondary Critical Path

```
hook_post_tool()
  ├── resolve_project()
  ├── SentinelEvent() → state.route_event()
  ├── state.update_context()
  ├── state.update_file_cache()           [LRU cache for arch sentinel]
  ├── extraction.run_all(events)
  │     ├── detect_hot_path()
  │     ├── detect_session_continuity()
  │     └── detect_commit_checkpoint()
  ├── arch_sentinel_heuristics.detect_large_module()
  ├── arch_sentinel_heuristics.detect_circular_import()
  ├── adversarial.analyze_code_change()
  └── heuristics.analyze_token_waste()
```

---

## 3. MUTATION MAP

### State Mutation Volume

| Module | Total Mutations | File I/O | In-Memory | Risk Level |
|--------|----------------|----------|-----------|------------|
| state.py | 52 | 28 (mkdir, chmod, write, touch, rename) | 24 (append, remove, pop, assign) | **HIGH** — most mutation-dense |
| daemon.py | 22 | 6 (PID file, token file) | 16 (list appends, dict clears) | MEDIUM |
| grpo.py | 17 | 0 | 17 (sos.* mutations) | **HIGH** — all mutations on shared SOSState object |
| neural_scorer.py | 12 | 0 | 12 (circuit breaker state) | LOW — self-contained |
| meta_grpo.py | 9 | 4 (meta_weights.json, meta_orbit.jsonl) | 5 (list appends) | MEDIUM |
| autoresearch.py | 8 | 0 | 8 (list appends, cycle_count) | LOW |

### grpo.py SOSState Mutation Flow (Critical)

`tune()` mutates a single SOSState object across 5 exit paths:

```
sos = self.state_manager.load_sos(mode)     # load

[Exit 1: No improvement]
  sos.orbit.append(current_score)            # mutate
  sos.iteration += 1                         # mutate
  sos.convergence_gap = 1.0 - current_score  # mutate
  save_sos(sos)                              # persist

[Exit 2: Constraint failure]
  sos.orbit.append(current_score)
  sos.iteration += 1
  save_sos(sos)

[Exit 3: Failed after blend]
  sos.orbit.append(current_score)
  sos.iteration += 1
  save_sos(sos)

[Exit 4: Accepted]
  sos.weights = normalized                   # mutate
  sos.orbit.append(final_score)              # mutate
  sos.iteration += 1                         # mutate
  sos.convergence_gap = 1.0 - final_score    # mutate
  sos.extraction_accept_rate = ...           # mutate
  sos.category_breadth = ...                 # mutate (try/except)
  sos.category_breadth_raw = ...             # mutate (try/except)
  save_sos(sos)                              # persist
```

**Finding**: `_get_sigma()` also mutates `sos.phase_start_iteration` and `sos.current_phase` BEFORE the tune logic runs. These mutations happen regardless of which exit path is taken. If `save_sos()` fails, these phase mutations are lost, causing phase detection to re-trigger on the next call.

### daemon.py In-Memory State

The daemon holds ephemeral state in closure variables:

```python
project_states: dict[str, StateManager]           # per-project state managers
project_grpos: dict[str, SentinelGRPO]            # per-project GRPO engines
project_interactions: dict[str, dict[str, list]]   # per-project, per-session interactions
project_turn_counts: dict[str, int]                # per-project turn counters
```

**Concern**: `project_interactions` is cleared every GRPO trigger (`s.clear()` at daemon.py:383). But `project_turn_counts` is never reset. This means `_turn_count` grows monotonically across GRPO cycles. If the daemon runs for days, `_turn_count` reflects total lifetime turns, not per-session turns. This affects `_confidence_stage()` which uses `turns < 10` as the cold-stage gate — after 10 turns total (not per-session), the system is never cold again.

---

## 4. RE-READ HOTPATH

### Proofforge (all-time, 702 events)

| File | Reads | Edits | Ratio | Pattern |
|------|-------|-------|-------|---------|
| **daemon.py** | **56** | **26** | **2.2x** | **GOD OBJECT — read to understand before each edit** |
| main.rs | 24 | 19 | 1.3x | Active development (balanced) |
| train_server.py | 19 | 24 | 0.8x | Write-heavy (good) |
| grpo.py | 14 | 20 | 0.7x | Write-heavy (good) |
| training_dynamics_summary.json | 11 | 0 | inf | Pure reference data — cache candidate |
| start.sh | 10 | 12 | 0.8x | Write-heavy |
| state.py | 9 | 7 | 1.3x | Slightly read-heavy |
| STUB2_PROMPT.md | 7 | 0 | inf | Pure reference — cache candidate |
| recall_learnings.py | 6 | 2 | 3.0x | **Read-heavy — 4 redundant reads** |
| memory-awareness.ts | 6 | 3 | 2.0x | Read-heavy |

### Forgestream (357 events)

| File | Reads | Edits | Ratio | Pattern |
|------|-------|-------|-------|---------|
| post_meeting.py | 4 | 0 | inf | Reference reads during enrichment |
| evaluator.py | 3 | 0 | inf | Reference reads during enrichment |

### Token Waste Estimate

daemon.py at 56 reads: assuming average 500 lines × 4 chars/token ≈ 500 tokens per read.
56 reads × 500 tokens = **28,000 tokens on daemon.py reads alone**.
If only 26 edits were productive, the 30 "understanding reads" wasted **~15,000 tokens**.

**Root cause**: daemon.py is 529 lines (just over the 500-line threshold). It's the most-touched file and the most complex. Every session that touches any hook logic must re-read it because the full pipeline context is needed.

---

## 5. IMPLEMENTATION STATUS — 3 Manuscript Changes

### Correction to Integration Map

My earlier integration map (data/integration_map_3_changes.md) was written before reading grpo.py:105+ and daemon.py:470+. The actual implementation status:

| Change | Spec Status | Implementation Status |
|--------|------------|----------------------|
| **1. Phase Transition** | SPEC_01 exists | **FULLY IMPLEMENTED** — `detect_phase_transition()` at grpo.py:117-167, `_get_sigma()` rewritten at grpo.py:184-200, `phase_start_iteration` on SOSState |
| **2. Threshold Fix** | SPEC_02 exists | **FULLY IMPLEMENTED** — `MODE_WEIGHT_BOUNDS` at config.py:93-97, entropy guard at grpo.py:263-272, `extraction_accept_rate` at grpo.py:299-304 |
| **3. Breadth Metric** | SPEC_03 exists | **FULLY IMPLEMENTED** — `compute_category_breadth()` at meta_grpo.py:29-60, `read_session_breadth()` at state.py:396-411, breadth multiplier in daemon.py:482-486, SOSState fields at models.py:54-55, config constants at config.py:34-36 |

### Remaining Issue: scoring.py Attribution

scoring.py:231-235 still uses all-or-nothing attribution:
```python
if previous.user_correction:
    previous.insights_dismissed = list(previous.injections_delivered)  # ALL
elif previous.task_completed:
    previous.insights_adopted = list(previous.injections_delivered)    # ALL
```

`extract_injection_category()` exists in meta_grpo.py and is used in daemon.py:478,483 for injection RANKING but NOT used in scoring.py for ATTRIBUTION. The 10x extraction_threshold penalty (if implemented in _heuristic_score) would still amplify false positives from this all-or-nothing scoring.

**This is the single remaining architectural gap across all 3 changes.**

---

## 6. ARCHITECTURAL FINDINGS

### F1. daemon.py:hook_user_prompt — Synchronous Pipeline Bottleneck

**Severity: WARNING**

Every user prompt synchronously runs: event routing → scoring → interaction tracking → [every 3 turns: 6 GRPO cycles + 1 meta-GRPO] → confidence staging → prompt analysis → stuck detection → pending injection read → priority ranking with breadth lookup → interference detection → noise budgeting.

The GRPO trigger (6 modes × 10 perturbations × evaluation) is compute-heavy. On a 3-turn cadence, the hook response time spikes. Claude Code hooks have a 5-second timeout for UserPromptSubmit (per start.sh:414 `"timeout": 5`).

**Recommendation**: Move GRPO triggering to a background task (like autoresearch_loop). The hook should record the interaction and return immediately. GRPO runs async on the next 2-minute scheduler tick.

### F2. grpo ↔ meta_grpo Circular Dependency

**Severity: INFO**

Lazy import at grpo.py:308 avoids load-time failure, but:
- Signature changes in `compute_category_breadth` won't be caught by type checkers
- The try/except at grpo.py:314 silently swallows import errors
- Testing requires both modules to be importable

**Recommendation**: Extract `compute_category_breadth` into a shared `breadth.py` module imported by both. Or accept the lazy import as pragmatic and document it.

### F3. _turn_count Never Resets

**Severity: WARNING**

`project_turn_counts` (daemon.py) and `state._turn_count` grow monotonically. After 10 turns total lifetime, the system permanently exits cold stage. After 50 turns, with convergence gap < 0.3, it enters aggressive mode permanently.

**Recommendation**: Reset turn count on session stop (daemon.py hook_stop), or use per-session turn count from interactions[sid].

### F4. SOSState Mutation Without Rollback

**Severity: INFO**

`_get_sigma()` mutates `sos.phase_start_iteration` and `sos.current_phase` before the tune logic. If tune() fails between _get_sigma and save_sos, phase state is inconsistent on next load (the PREVIOUS save had the old phase).

**Recommendation**: Defer phase mutation until the save point, or load a fresh copy for _get_sigma.

### F5. Double load_sos in Injection Ranking

**Severity: WARNING (token waste)**

daemon.py:484 calls `state.load_sos(c["mode"])` inside a loop over candidates. Each `load_sos` reads `sos_state.json` from disk. With N candidates across M modes, this is up to N disk reads per prompt.

```python
# Current (daemon.py:483-484):
cat = extract_injection_category(c["text"], state.load_sos(c["mode"]).weights)
breadth_val = state.load_sos(c["mode"]).category_breadth.get(cat, 0.5) if cat else 0.5
```

Two `load_sos()` calls per candidate. For 4 candidates = 8 JSON file reads, when 1-2 would suffice (cache per mode).

**Recommendation**: Load SOS state once per mode into a dict before the ranking loop.
