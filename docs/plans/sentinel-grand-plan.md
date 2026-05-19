# Sentinel Grand Plan: Infrastructure → Intelligence

**Created**: 2026-04-01 by Insight Miner
**Status**: Active
**GRPO T=0 Baseline**: All modes flat (0.5025), 28-29 iterations, 0 weight changes

---

## Phase 0: Signal Quality Foundation (THE "LEAN VERIFIER")

**Goal**: Replace heuristic reward with binary ground truth.
**Priority**: P0 — everything depends on this.

### 0.1 Explicit /adopt and /dismiss Commands
**What**: Add two new endpoints to daemon_api.py:
- `POST /adopt` — user explicitly marks an injection as helpful
- `POST /dismiss` — user explicitly marks an injection as unhelpful
- Each records the injection_id, mode, category, and timestamp
- Feed directly into GRPO as binary signal (adopted=1.0, dismissed=0.0)

**Why**: This is the Lean 4 verifier. User intent, not regex guesses.

**Implementation**: 
- New endpoints in daemon_api.py (~30 lines each)
- New slash commands: `/sentinel-adopt` and `/sentinel-dismiss` in mode skills
- Integration with scoring.py: when explicit signal exists, override heuristic
- Weight: explicit signal = 10x weight vs heuristic signal

### 0.2 Heuristic Scoring Enrichment (Break 3 Fix)
**What**: Add scoring signals beyond correction/completion:
- Tool chain fingerprint score (Read→Read→Edit = 0.3, Grep→Read→Edit = 0.7)
- Prompt complexity score (constraints, file refs, question vs imperative)
- Time-to-next-prompt (short = satisfied, long = thinking/stuck)
- Edit success rate (edit followed by no correction = good)

**Why**: Even with explicit signals, most turns won't have them. Heuristic scoring needs to produce VARIANCE, not flat 0.5.

### 0.3 Scoring History Persistence
**What**: The /scoring/history endpoint returns 0 entries. Fix: persist scoring results to scoring_history.jsonl alongside trajectory data.
**Why**: Can't debug the scoring pipeline if scores aren't stored.

---

## Phase 1: Monitoring Infrastructure (IMMEDIATE)

### 1.1 GRPO Heartbeat ✅ DONE
- grpo_heartbeat.sh created and tested
- Shows evaluator scores, weight changes, SOS state

### 1.2 Tipping Point Detector ✅ DONE
- grpo_tipping_detector.py created
- Detects: learning onset, phase transitions, first weight change, adoption signal

### 1.3 GRPO Canary ✅ DONE
- Injected canary insight (te-canary-001) to proofforge-079c4a
- Will verify adoption signal path on next working session

### 1.4 Inverse Injection Test (after GRPO learns)
- Inject deliberately low-quality insight
- Verify priority ranking suppresses it
- Schedule: after 50+ turns of learning

### 1.5 Per-Mode Prediction Tracking
- Store T=0 predictions in memory system ✅ DONE
- Compare actual weights vs predictions every 50 turns
- Track: PF→specificity, OT→security, IM→patterns, AS→coherence, TE→read_efficiency

---

## Phase 2: Level Completion

### 2.1 Level 2: AutoResearch Activation
**Current**: Monitoring a flat system. Pattern 2 (convergence stall) and Pattern 4 (weight collapse) had no real data.
**Fix**: AutoResearch is already built and running. With GRPO now active, its patterns will fire on real data. No code change needed — just verify it detects the first weight change.
**Validation**: After 15 turns, check context_library for new research_finding entries.

### 2.2 Level 4: Meta-AutoResearch (NEW BUILD)
**What**: A second-order AutoResearch that monitors AutoResearch's hypothesis quality.
**Design**:
- Reads AutoResearch findings from context_library.jsonl
- Tracks which hypotheses were confirmed (GRPO acted on them) vs false positives
- Adjusts hypothesis generation to favor high-confirmation patterns
- Runs every 60 minutes (2x AutoResearch interval)
**Implementation**: New file meta_autoresearch.py (~150 lines)
- `_evaluate_hypotheses()`: reads context_library, cross-refs with GRPO trajectory
- `_adjust_patterns()`: increases/decreases confidence of pattern generators
- Integrated into daemon lifespan as async background task

### 2.3 Level 5: Braintrust 5 Missing Streams
**What**: Wire 5 data streams into Braintrust:
1. Thinking blocks (from stop hook transcript parsing)
2. Full prompt text (remove 100-char truncation)
3. GRPO optimization data (weights, convergence, evaluator scores)
4. Correction/adoption signals (the ground truth for cross-session analysis)
5. File content diffs (Edit/Write only, capped at 2KB)

**Implementation**: New file braintrust_forwarder.py (~200 lines)
- Async fire-and-forget POSTs to Braintrust API
- Circuit breaker pattern (from neural_scorer.py)
- Called from daemon hooks after scoring/GRPO/injection events
- No latency impact on hook response (background task)

### 2.4 Level 6: Cross-Project Transfer (NEW BUILD)
**What**: Compare GRPO weight profiles across proofforge, forgestream, stone-and-co-dashboard.
**Design**:
- After GRPO has learned per-project (100+ turns each), compute:
  - Cross-project weight correlation per mode
  - Categories that transfer (e.g., OT.security works everywhere)
  - Categories that don't transfer (e.g., PF.specificity varies by domain)
- Pre-seed new projects with transferred weights
**Implementation**: New file cross_project.py (~100 lines)
- `transfer_weights(source_project, target_project, mode)`: copies weights with confidence scaling
- Called manually or from AutoResearch when new project registered

### 2.5 Level 7: Neural Scorer (NEW BUILD)
**What**: Train a classifier to predict P(adoption | injection_text, context).
**Prerequisites**: 500+ (injection, outcome) pairs from rolling window data
**Design**:
- Export labeled data from GRPO trajectory + adoption records
- Fine-tune small model (e.g., distilbert) on adoption prediction
- Deploy on RunPod serverless endpoint
- Wire into GRPO evaluator (already has circuit breaker + fallback)
**Timeline**: After 500+ turns of real GRPO signal (~2-4 weeks)

---

## Phase 3: DAG v3 Implementation

### 3.1 Mandatory IM Synthesis Step
**What**: Add synthesis gate between PF/AS output and OT verification.
**Implementation**:
- New injection tag: [SYNTHESIS_REQUIRED]
- When PF and AS both produce specs, daemon queues a synthesis request to IM
- IM merges, resolves conflicts, produces unified spec
- Working terminal receives synthesis, not raw PF spec

### 3.2 Conflict Resolution
**What**: When PF and IM disagree, resolve via:
- (a) Which better serves stated goal
- (b) Meta-GRPO weight comparison (higher-weighted mode wins)
- (c) Coach tiebreak if weights are within 0.05

### 3.3 GRPO-Aware Routing
**What**: DAG routing decisions feed back to GRPO:
- Direct-inject fixes: outcome tracked as "routing_efficiency" in TE weights
- Full-DAG changes: outcome tracked as "coordination_quality" in Coach weights
- The DAG itself is an injection that gets adopted/dismissed

### 3.4 Daemon Observability of DAG
**What**: Log DAG executions as structured events:
- `dag_start`, `dag_phase`, `dag_synthesis`, `dag_complete`
- Track: modes involved, time per phase, conflicts resolved, implementation fidelity
- AutoResearch Pattern 6: DAG efficiency detection

---

## Phase 4: Creative Meta-Mode

### 4.1 Novelty Generator
**What**: A systematic process for generating creative improvements.
**Design**: Run after each IM consumption cycle:
- Scan recent events for patterns not covered by existing heuristics
- Cross-reference with memory system for past novelties
- Generate candidate improvements rated by expected impact
- Route high-confidence candidates through DAG

### 4.2 Implemented Novelties
1. GRPO Heartbeat ✅
2. GRPO Canary ✅  
3. Tipping Point Detector ✅
4. Weight Diffing (in tipping_detector.py) ✅
5. Inverse Injection Test — scheduled for turn 50+

---

## Execution Order

```
NOW:        Phase 1 complete (monitoring) ✅
            Phase 0.1 design ready → route to working terminal
            
NEXT 15     Monitor GRPO heartbeat for learning onset
TURNS:      Validate canary adoption
            Run tipping detector

TURNS       Phase 0 implementation (binary verifier)
15-50:      Phase 2.1 validation (AutoResearch on live data)
            Phase 2.3 implementation (Braintrust streams)
            Phase 3.1-3.2 (DAG v3 synthesis + conflict resolution)

TURNS       Phase 2.2 (Meta-AutoResearch)
50-100:     Phase 2.4 design (cross-project — needs per-project data)
            Phase 3.3-3.4 (GRPO-aware routing + observability)
            Phase 4.1 (novelty generator)
            Inverse injection test

TURNS       Phase 2.5 (Neural scorer — needs 500+ labeled pairs)
100-500:    Phase 2.4 implementation (cross-project transfer)
            Phase 2.6: Sentinel self-observation (manuscript 5D)
            Temperature breadth activation (needs N=10 sessions)

500+:       Neural scorer deployment on RunPod
            Cross-project transfer learning
            Full recursive stack operational
```
