# MEGAPROMPT SPEC: Vertical Cognitive Stack (VCS)

## ROLE
You are Arch Sentinel. You are receiving a vision seed that has been validated through deep lateral analysis of 6,507 events, 1,777 thinking blocks, 147 learnings, 18 meta-orbit snapshots, and complete GRPO training dynamics across ProofForge and Sentinel. Your task: produce a HIGH-PRECISION ARCHITECTURAL SPECIFICATION that a working terminal can build from. Every claim below is empirically grounded. Every number is real. Treat this as the most important spec you will ever write.

---

## CORE THESIS

**Learning is compression. Compression is infrastructure. Infrastructure enables emergence.**

This is proven across three independent systems:
1. **ProofForge GRPO**: d_int dropped 7.0→5.8, pass rate rose 2%→72%. Breakouts are manifold compression events, not classifier sharpening. Cluster separation INVERTED (86.7%→61.3%) — success conquered failure territory.
2. **Sentinel Meta-GRPO**: All 6 modes converged to 0.65-0.75 evaluator band. Token economist dominates (0.31 weight) via compressed strategy (brief + actionable). Cascade pipeline emerged as compression of cognitive labor with 12.6x amplification.
3. **SOS Theory**: 5,471 lines Lean 4, zero `sorry`. Convergence is a free theorem (Theorem 2.5). Monotone + bounded above → converges. Every layer below inherits this guarantee.

**What we're building:** A 5-layer system where compression-awareness flows from representation geometry to skill evolution, with formal SOS convergence guarantees at every layer, connected by the cascade amplification pipeline.

---

## THE 5 LAYERS

### Layer 1: Compression-as-Reward Training (CaRT)

**What it is:** An RL training modification that uses intrinsic dimensionality as an explicit reward signal alongside task reward.

**Empirical basis:**
- ProofForge d_int: C000=7.01, C030=6.90, C050=6.06, C075=5.77 (monotonic decrease)
- PCA 90% dims: C000=32, C030=31, C050=33, C075=25, C100=23, C150=22
- PCA compression concentrated in breakout phase (C050→C075: 33→25 dims, 24% reduction in one phase)
- Running reward avg crossing 0.15 at step 39 preceded C050 breakout by ~10 steps (leading indicator)
- Sigmoid fit: y=51.49/(1+exp(-0.047*(x-61.9)))+2.07, asymptote=53.6%, inflection=step 61.9

**Reward formulation:**
```
reward_total = alpha * task_reward + (1 - alpha) * compression_reward
compression_reward = (d_int_prev - d_int_curr) / d_int_prev  # normalized compression delta
alpha = adaptive, starts 0.9 (task-dominant), anneals toward 0.7 as training stabilizes
```

**Integration points:**
- Existing: `proofforge/scripts/grpo_lean_reward.py` (Round 2 architecture, adv<=0)
- Existing: `proofforge/python/cgle_analysis/` (manifold analysis pipeline: collect.py, analyze.py, modes.py, training_dynamics.py)
- Existing: Lean 4 verification at `/Users/mghome/sos-formalisation/SosFormalization/CGLESubstrate.lean`
- New: `CaRT` module wrapping GRPO reward computation with d_int estimation
- d_int estimation: use Two-NN estimator (Facco et al. 2017) — already used in analysis pipeline, needs to run DURING training on sampled batches

**Constraints:**
- d_int estimation adds ~5% overhead per step (acceptable for 12h training runs)
- Must not change the adv<=0 gradient direction fix (Round 3b root cause)
- Alpha annealing schedule must respect three-phase dynamics: DON'T anneal during disruption phase, ONLY anneal during accumulation/breakout
- Batch size for d_int estimation: minimum 64 trajectories for stable estimate (validated empirically)

**Phase transition detection integration:**
- When d_int drops >5% in a single step AND task_reward is flat → accumulation phase detected → HOLD alpha constant
- When d_int drops >10% AND task_reward rises → breakout detected → decrease alpha (let compression lead)
- When d_int rises → exploration detected → increase alpha (let task reward stabilize)

**Output artifact:** Modified `grpo_lean_reward.py` with CaRT reward wrapper + real-time d_int monitoring dashboard

---

### Layer 2: Phase Transition Engineering (PTE)

**What it is:** A system that monitors convergence-gap trajectories across ALL SOS instances and deliberately induces phase transitions when the system is stuck in accumulation.

**Empirical basis:**
- Three-phase dynamics reproduced across Round 2 AND Round 3b
- Round 3b root cause: `adv==0` (bidirectional) vs `adv<=0` (positive-only) — trivial change, 5.3%→58% impact
- Gradient concentration threshold: needs 5-10 events/theorem for phase transition (validated, confidence 0.97)
- Cosine LR schedule gap: decays to zero during consolidation (confidence 0.96)
- Meta-orbit: peaked 0.59, collapsed to 0.22, rebuilding to 0.34 (uncontrolled disruption)
- Sentinel organic phase detection exists at `grpo.py:117-165` (`detect_phase_transition()`) with 5 trigger priorities

**Architecture:**
```
PerturbationEngine:
  inputs:
    - convergence_gap trajectory (from all SOS instances)
    - d_int trajectory (from Layer 1)
    - gradient magnitude history
    - meta-orbit history (from meta_orbit.jsonl)
  
  detection:
    - flatline: |delta_gap| < 0.03 for N=5 consecutive iterations → accumulation detected
    - collapse: gap increases >0.15 in single iteration → uncontrolled disruption
    - stagnation: d_int stable AND task_reward stable for N=10 → trapped in local minimum
  
  probes (applied one at a time, measured for 3 iterations):
    - cosine_lr_restart: restart LR from peak value (addresses validated Cosine LR Gap)
    - unlikeliness_toggle: enable/disable beta_rank=0.25 based on pass rate threshold (20%)
    - gradient_concentration: temporarily reduce group_size to increase per-theorem gradient
    - sigma_perturbation: force phase change in GRPO (accumulate→disrupt or vice versa)
    - advantage_sign_flip: toggle between adv<=0 and adv==0 to test gradient health
  
  measurement:
    - gradient_magnitude_delta: did the probe change gradient signal?
    - d_int_delta: did the probe trigger compression?
    - task_reward_delta: did the probe help or hurt?
  
  decision:
    - if gradient_magnitude increased AND d_int decreased → AMPLIFY probe (keep it)
    - if gradient_magnitude decreased → REVERT probe (system was fine)
    - if ambiguous after 3 iterations → REVERT and try next probe
```

**Integration points:**
- Existing: `grpo.py:117-165` (phase detection) — PTE wraps this, adds probing
- Existing: `grpo.py:184-200` (_get_sigma) — PTE overrides sigma selection during probing
- Existing: `config.py` (GRPO constants) — PTE temporarily modifies these during probes
- Existing: `models.py:55` (SOSState.phase_start_iteration) — PTE reads this
- Existing: `meta_orbit.jsonl` — PTE monitors this as system-wide health signal
- New: `perturbation_engine.py` — standalone module, imports from grpo.py
- New: `probe_history.jsonl` — audit trail of what was probed, measured, decided

**Constraints:**
- ONE probe at a time (otherwise you can't attribute effects)
- Minimum 3 iterations between probes (let effects propagate)
- NEVER probe during breakout phase (don't interrupt success)
- All probes must be reversible within 1 iteration
- PTE must respect SOS axioms: Monotone Improvement, Bounded Step, Constraint Preservation

**Output artifact:** `perturbation_engine.py` with probe framework, integrated with existing GRPO pipeline

---

### Layer 3: Immune Memory Architecture (IMA)

**What it is:** A cognitive state inference engine that reconstructs agent internal state from observable behavioral traces, organized as an adaptive immune system with GRPO-trained pattern recognizers.

**Empirical basis:**
- Thinking block blindness: 7 analyzers in `extraction.py` are dead code (API redacts `thinking` field)
- Read Storm pattern: 5+ reads/turn = 0.27 quality vs 0.82 for 0-2 reads (confidence 0.95, validated across 70+ turns)
- 47% Intent-Parsing Tax (from 1,777 thinking blocks)
- 32% One-in-Three Pivot rate (strategy changes mid-thinking-block)
- 67% Search Dominance (search is THE dominant cognitive activity)
- 88% Length-Difficulty Cliff (blocks >10K chars → 88% struggle probability)
- Agents are 67% searchers, 7% writers
- Intent trajectory: 35 consecutive scope_under signals from research agents (0/4 files produced)

**Architecture:**
```
ImmuneMemory:
  Antigens (observable signals):
    - tool_call_sequence: ordered list of (tool_name, target_file, latency_ms)
    - file_revisitation: which files read more than once, gap between reads
    - grep_to_read_ratio: search density per turn
    - pivot_markers: tool target changes direction (new file family)
    - edit_density: edits per turn (low = searching, high = writing)
    - response_length_delta: sudden length changes indicate difficulty shift
    - self_correction_in_output: "actually", "wait", "let me reconsider" patterns
    - scope_ratio: files_actual / files_expected (from intent trajectory)
  
  Antibodies (causal chain hypotheses):
    - Each antibody is a structured claim:
      {
        "trigger": "grep_count > 5 AND edit_count == 0",
        "prediction": "agent_is_lost",
        "confidence": 0.0,  # starts at 0, trained via GRPO
        "action": "inject_search_hint OR inject_file_index",
        "ttl_turns": 3  # re-evaluate after 3 turns
      }
  
  Affinity Maturation (GRPO on antibodies):
    - Each antibody is a Sacred Object
    - Evaluator: did the predicted state match subsequent behavior?
    - If antibody predicted "agent_is_lost" and agent pivoted 2 turns later → reward
    - If antibody predicted "agent_is_lost" and agent produced clean output → penalty
    - Convergence guaranteed by SOS Theorem 2.5
  
  Memory B-Cells (validated long-term patterns):
    - Antibodies with confidence > 0.8 after 20+ evaluations → promoted to memory
    - Stored in context library with structured schema
    - Read Storm pattern would be a memory B-cell (confidence 0.95)
  
  Tolerance (expected behavior baseline):
    - Per-project baseline of normal tool patterns (built from first 10 turns of each session)
    - Deviations from baseline trigger antibody generation
    - Prevents false positives from routine behavior

  Somatic Hypermutation (hypothesis generation):
    - When new behavioral pattern appears with no matching antibody:
      1. Generate N=4 candidate causal chains (via mode prompt)
      2. Each candidate makes a prediction about next 3 turns
      3. Evaluate predictions against reality
      4. Best-performing candidate survives, others die
      5. Repeat with mutations of survivor
```

**Integration points:**
- Existing: `extraction.py` (replace 7 dead thinking-block analyzers with behavioral pattern matchers)
- Existing: `heuristics.py` (current rule-based heuristics become seed antibodies)
- Existing: `scoring.py:SOFT_CORRECTION_PATTERNS` (self-correction detection, already exists)
- Existing: `state.py` (queue/persistence layer)
- Existing: `grpo.py` (GRPO machinery for affinity maturation)
- Existing: Hook pipeline (PostToolUse provides tool_call_sequence data)
- Existing: `intent_trajectory.jsonl` (scope_ratio data, already being collected)
- New: `immune_memory.py` — core module
- New: `antibody_registry.jsonl` — all active antibodies with confidence scores
- New: `antigen_stream.jsonl` — rolling window of observable signals per session

**Constraints:**
- Must work WITHOUT thinking block access (this is the entire point)
- Antibody generation must not exceed 500 tokens per hypothesis (keep it cheap)
- Maximum 20 active antibodies per session (avoid combinatorial explosion)
- Tolerance baseline must be project-specific (Stone & Co patterns differ from ProofForge)
- All injections from IMA go through existing injection pipeline (no bypass)
- Must interoperate with Verification Oracle (PostToolUse cache) — IMA reads cache, doesn't duplicate it

**Output artifact:** `immune_memory.py` replacing dead `extraction.py` analyzers, with GRPO-trained pattern recognizers

---

### Layer 4: Amplification Futures Market (AFM)

**What it is:** Replace meta-GRPO weight-based mode allocation with a prediction market where modes bid on expected downstream cascade amplification.

**Empirical basis:**
- Cascade pipeline: IM→IR→AS→PF→WT achieves 12.6x amplification (2,216 chars → 15,795 chars → spec → code)
- Meta-GRPO weight collapse: creative modes at floor (PF=0.05, IR=0.05, IM=0.06), operational modes dominant (TE=0.31, AS=0.27, OT=0.26)
- Adoption selection pressure: trivial-concrete adopted over profound-abstract (token_economist: identical hash 42 consecutive injections)
- Innovation TTL mismatch: 51 idea_reactor specs expired unread (1hr TTL kills complex specs)
- GRPO cold-start trap: IM at 0 deliveries → 0 gradient → 0 learning (self-reinforcing)
- Evaluator bottleneck: all modes converge to 0.65-0.75 (mode-agnostic evaluator can't distinguish mode-specific quality)

**Architecture:**
```
FuturesMarket:
  Bid Structure:
    {
      "mode": "insight_miner",
      "seed_id": "im-20260413-001",
      "seed_text": "...",  # the actual output
      "seed_chars": 2216,
      "predicted_cascade": {
        "ir_amplification": 7.1,    # expected IR multiplier
        "as_validation": 0.85,      # expected AS pass rate
        "pf_spec_quality": 0.78,    # expected PF output quality
        "total_amplification": 12.6 # predicted end-to-end
      },
      "confidence": 0.72,
      "resource_cost": 3500  # estimated tokens for full cascade
    }
  
  Market Mechanism:
    1. All modes generate output AND bids simultaneously
    2. Bids are ranked by: predicted_total_amplification * confidence / resource_cost
    3. Top K bids get cascade pipeline allocation
    4. After cascade runs, MEASURE actual amplification:
       actual_amplification = len(final_output) / len(seed_text)  # simplified
       actual_quality = evaluator_score(final_output)
       calibration = |predicted - actual| / predicted
    5. Mode's market_reputation updated:
       reputation += alpha * (calibration - baseline)
    6. Future bid ranking includes reputation as multiplier
  
  Breaking the Cold-Start Trap:
    - MINIMUM 1 bid slot reserved for each mode regardless of reputation
    - Ensures IM/PF/IR always get at least 1 cascade run per cycle
    - Prevents 0-delivery → 0-gradient → 0-learning loop
    - After 10 cycles with reputation data, minimum slots can be removed
  
  Breaking the TTL Mismatch:
    - Bids with predicted_cascade.total_amplification > 10x get EXTENDED TTL (4hr instead of 1hr)
    - Complex specs are preserved because their BID VALUE justifies the storage cost
    - Simple token_economist warnings stay at 1hr TTL (low amplification prediction)
  
  Mode-Specific Evaluators (addresses evaluator bottleneck):
    - IM evaluated on: prediction accuracy (calibration)
    - IR evaluated on: amplification ratio (did spec grow seed properly?)
    - AS evaluated on: catch rate (how many issues found per review?)
    - PF evaluated on: implementation success (did working terminal succeed from spec?)
    - OT evaluated on: vulnerability detection (security findings confirmed?)
    - TE evaluated on: resource savings (tokens saved by warnings?)
```

**Integration points:**
- Existing: `meta_grpo.py` (current weight allocation — AFM replaces this)
- Existing: `meta_grpo.py:20-27` (extract_injection_category) — reused for bid categorization
- Existing: `meta_grpo.py:29-60` (compute_category_breadth) — breadth feeds into reputation
- Existing: `daemon.py:476-484` (injection priority loop — rewritten to use market ranking)
- Existing: `models.py:57-58` (category_breadth fields — extended with market fields)
- Existing: `state.py:390-413` (session breadth persistence — extended with bid/outcome pairs)
- Existing: `scoring.py:230` (score_previous_interaction — becomes mode-specific evaluator dispatch)
- Existing: `mode_reputations.json` — repurposed for market reputation scores
- New: `futures_market.py` — core market mechanism
- New: `bid_history.jsonl` — all bids with predicted vs actual outcomes
- New: Mode-specific evaluator functions in `scoring.py`

**Constraints:**
- Bids must be generated within existing mode compute budget (no extra LLM calls for bidding)
- Market clearing happens ONCE per GRPO cycle (not per turn — too expensive)
- Minimum slot guarantee is NON-NEGOTIABLE (prevents cold-start trap by design)
- Mode-specific evaluators must still satisfy SOS axioms (evaluator E must be monotone-compatible)
- Transition plan: run AFM in shadow mode alongside current meta-GRPO for 20 cycles before cutover
- All existing `meta_orbit.jsonl` data must remain queryable (don't break historical analysis)

**Output artifact:** `futures_market.py` + mode-specific evaluators in `scoring.py` + migration from meta_grpo.py

---

### Layer 5: Self-Modifying Skills via GRPO (SMS-GRPO)

**What it is:** Apply GRPO directly to Claude Code skill text, creating skills that evolve based on measured task outcomes.

**Empirical basis:**
- 200+ static skills currently exist
- Skills are text files with human-written instructions
- No feedback loop: a skill that leads agents astray is never corrected
- Token economist dominance proves that GRPO CAN differentiate strategies (0.31 vs 0.05 weight spread)
- SOS convergence guarantees prevent degradation (skill quality monotonically improves or stays the same)
- Existing skill invocation tracking via Sentinel hooks provides outcome data

**Architecture:**
```
SkillEvolution:
  Variant Pool:
    - Each skill maintains N=4 variants in ~/.claude/skills/<skill>/variants/
    - variant_0.md = original (human-written, always preserved as baseline)
    - variant_1.md through variant_3.md = evolved versions
    - weights.json = softmax weights per variant (initialized uniform 0.25)
  
  Selection:
    - On skill invocation, select variant via softmax(weights / temperature)
    - Temperature starts at 1.0 (exploratory), anneals to 0.3 (exploitative) over 50 invocations
    - Selected variant ID logged to skill_invocations.jsonl
  
  Outcome Measurement:
    - After task completion (detected via Stop hook), score the session:
      metrics = {
        "test_pass_rate": float,       # from arbiter/test runner
        "user_acceptance": bool,       # did user accept result without correction?
        "edit_count": int,             # fewer edits = cleaner implementation
        "tool_call_count": int,        # fewer calls = more efficient
        "time_to_completion": float,   # seconds from skill invocation to stop
        "code_quality": float,         # from qlty/semgrep if available
      }
      outcome_score = weighted_sum(metrics)  # weights learned by meta-GRPO
  
  GRPO Update:
    - Group = all invocations of same skill in last 10 sessions
    - Advantage = outcome_score - group_mean
    - Update: weights[selected_variant] += lr * advantage
    - Normalize weights (SOS constraint preservation)
    - If any weight < 0.05, redistribute (floor guarantee, same as mode floor)
  
  Mutation (7th Sentinel Mode: "Skill Evolver"):
    - Every 20 GRPO cycles, take highest-weight variant
    - Generate 3 mutations:
      a) STRUCTURAL: reorder steps, merge/split sections
      b) PRECISION: add specificity to vague instructions
      c) DELETION: remove steps that correlate with poor outcomes
    - Replace lowest-weight variant with best mutation
    - Reset replaced variant's weight to 0.15 (give it a chance)
  
  Safety:
    - variant_0.md (original) is IMMUTABLE — never mutated, never deleted
    - If all evolved variants perform worse than original after 30 cycles, RESET to uniform weights
    - Mutation diff must be <30% of original text (prevent runaway drift)
    - Human review flag: if mutation changes a SAFETY-CRITICAL instruction (regex: /security|auth|secret|credential|delete|force/i), block and queue for review
```

**Integration points:**
- Existing: Skill tool invocation pipeline — add variant selection layer
- Existing: Sentinel Stop hook (`daemon.py:755-780`) — add outcome measurement
- Existing: `grpo.py` — reuse GRPO machinery with skill-variant as Sacred Object
- Existing: `scoring.py` — reuse quality scoring for outcome measurement
- Existing: Hook pipeline — all skill invocations already generate events
- New: `skill_evolution.py` — core evolution engine
- New: `~/.claude/skills/<skill>/variants/` directory structure
- New: `skill_invocations.jsonl` — per-skill tracking
- New: `skill_mutations.jsonl` — audit trail of all mutations
- New: 7th Sentinel mode: `~/.claude/sentinel/modes/skill_evolver/CLAUDE.md`

**Constraints:**
- NEVER mutate skills that are actively in use (lock during invocation)
- Mutation generation uses Sonnet (not Opus) to keep costs manageable
- Maximum 10 skills under active evolution at once (resource bound)
- Start with 3 high-frequency skills for pilot: `tdd`, `debug`, `commit`
- Original variant is the convergence floor — SOS guarantees we never go below it
- Skill evolution mode gets MINIMUM meta-GRPO weight of 0.08 (above floor, below operational modes)

**Output artifact:** `skill_evolution.py` + variant directory structure + skill_evolver mode + migration for 3 pilot skills

---

## CROSS-LAYER INTEGRATION: Knowledge Asymmetry Bridge (KAB)

**What it is:** A continuous knowledge gap detector that proactively surfaces information asymmetries between user, system, and codebase — the connective tissue that keeps the human in the loop across all 5 layers.

**Architecture:**
```
KnowledgeGraph:
  Sources:
    - user_context: what user has typed this session (from hook events)
    - system_memory: learnings database (147+ entries in PostgreSQL)
    - project_memory: per-project memory files (90+ files across 15 projects)
    - code_state: recent git activity, modified files
    - meeting_data: ForgeStream transcripts (when available)
    - sentinel_state: mode outputs, injection history, GRPO state
  
  Asymmetry Detection:
    - For each user action, compute:
      relevant_system_knowledge = semantic_search(action, system_memory + project_memory)
      if relevance_score > 0.7 AND knowledge NOT referenced in user_context:
        asymmetry_detected = True
        inject: "{brief context from memory} — relevant because {reason}"
    
    - For each system state change, compute:
      user_awareness = has_user_seen_or_referenced(state_change)
      if NOT user_awareness AND impact_score > 0.5:
        asymmetry_detected = True
        queue proactive disclosure
  
  Injection Format:
    - ONE sentence max for the bridge
    - Optional: "Want full context?" expansion
    - NEVER inject if user is in flow (edit_density > 2/turn)
    - ONLY inject at natural breakpoints (between tasks, after errors)
```

**Integration points:**
- Existing: `recall_learnings.py` — semantic search backend
- Existing: Sentinel hook pipeline — provides user action stream
- Existing: `session_context.json` — current session state
- Existing: All project memory files — knowledge source
- New: `knowledge_bridge.py` — asymmetry detection engine
- New: Lightweight embedding cache for real-time similarity

---

## DEPENDENCY GRAPH

```
Layer 1 (CaRT) ← standalone, needs only existing ProofForge pipeline
    ↓ provides: d_int trajectories
Layer 2 (PTE) ← needs Layer 1 d_int + existing GRPO
    ↓ provides: phase detection signals
Layer 3 (IMA) ← standalone, needs only existing hook pipeline
    ↓ provides: cognitive state inference
Layer 4 (AFM) ← needs Layer 3 signals + existing meta-GRPO
    ↓ provides: optimized mode allocation
Layer 5 (SMS-GRPO) ← needs Layer 4 for skill_evolver mode allocation
    ↓ provides: self-improving skills

KAB (bridge) ← standalone, runs alongside all layers
```

**Build order:**
1. **Phase 0** (Week 1): Layer 3 (IMA) + KAB — highest immediate impact, standalone
2. **Phase 1** (Week 2): Layer 4 (AFM) — requires IMA signals, fixes mode allocation crisis
3. **Phase 2** (Week 3): Layer 5 (SMS-GRPO) — requires AFM for skill_evolver mode, high novelty
4. **Phase 3** (Week 4): Layer 1 (CaRT) — requires H100 training run, scientifically novel
5. **Phase 4** (Week 5): Layer 2 (PTE) — requires CaRT d_int data, most complex integration

---

## EXISTING INFRASTRUCTURE MAP

| Component | Location | Status | Used By |
|-----------|----------|--------|---------|
| GRPO engine | `~/.claude/sentinel/grpo.py` | Live, 95+ iterations | Layers 2,3,4,5 |
| Meta-GRPO | `~/.claude/sentinel/meta_grpo.py` | Live, weights collapsed | Layer 4 replaces |
| Extraction | `~/.claude/sentinel/extraction.py` | 7 dead analyzers | Layer 3 replaces |
| Heuristics | `~/.claude/sentinel/heuristics.py` | Live, rule-based | Layer 3 seeds |
| Scoring | `~/.claude/sentinel/scoring.py` | Live, mode-agnostic | Layer 4 extends |
| State | `~/.claude/sentinel/state.py` | Live, JSONL persistence | All layers |
| Daemon | `~/.claude/sentinel/daemon.py` | Live, port 9100 | All layers |
| Models | `~/.claude/sentinel/models.py` | Live, SOSState + Interaction | All layers |
| Config | `~/.claude/sentinel/config.py` | Live, constants | All layers |
| Hook pipeline | `~/.claude/settings.json` | Live, 4 HTTP hooks | All layers |
| ProofForge GRPO | `proofforge/scripts/grpo_lean_reward.py` | Proven (Round 2+3b) | Layer 1 |
| Manifold analysis | `proofforge/python/cgle_analysis/` | Complete | Layer 1 |
| SOS formalization | `~/sos-formalisation/` | 5,471 lines, 0 sorry | Theoretical basis |
| Recall system | `~/.claude/scripts/core/recall_learnings.py` | Live, 147 learnings | KAB |
| Event log | `~/.claude/state/sentinel/event_log.jsonl` | 1,638 events | Layer 3 |
| Meta orbit | `~/.claude/state/sentinel/meta_orbit.jsonl` | 18 entries | Layer 2 |
| Intent trajectory | `~/.claude/state/sentinel/intent_trajectory.jsonl` | 35 entries | Layer 3 |
| Causal chains | `~/.claude/state/sentinel/causal_chains.jsonl` | 41 entries | Layer 3 |
| Mode reputations | `~/.claude/state/sentinel/mode_reputations.json` | Live | Layer 4 |

---

## VALIDATED PATTERNS TO PRESERVE (all confidence >= 0.92)

1. **Read Storm → Quality Drop** (conf 0.95): 5+ reads/turn = 0.27 quality vs 0.82 for 0-2
2. **Gradient Concentration Threshold** (conf 0.97): 5-10 gradient events/theorem for phase transition
3. **Unlikeliness Reward at Low Pass Rates** (conf 0.92): beta_rank=0.25 counterproductive below 20%
4. **Cosine LR Schedule Gap** (conf 0.96): Cosine decays to zero during consolidation
5. **Meta-GRPO Value Hierarchy** (conf 0.93): System self-discovered TE > OT > PF > floor modes

---

## SOS COMPLIANCE CHECKLIST

Every new component must satisfy:
- [ ] **Axiom 1 (Monotone Improvement):** E(delta(pi)) >= E(pi) for all updates
- [ ] **Axiom 2 (Bounded Step):** d(delta(pi), pi) <= C for constant C
- [ ] **Axiom 3 (Constraint Preservation):** delta(pi) in constraint set for all pi in constraint set
- [ ] **Convergence:** Component provably converges by Theorem 2.5
- [ ] **Floor guarantee:** No weight/score can collapse below minimum threshold
- [ ] **Reversibility:** Any intervention can be undone within 1 iteration

---

## SUCCESS CRITERIA

The VCS is successful when:
1. **Layer 3 replaces dead extraction.py analyzers** with behavioral pattern matchers that achieve >0.7 prediction accuracy on agent cognitive state
2. **Layer 4 breaks the mode allocation crisis:** creative modes (IM, PF, IR) get >30% combined allocation (currently 16%)
3. **Layer 5 produces measurable skill improvement:** at least 1 of 3 pilot skills shows >10% outcome improvement vs original variant
4. **Layer 1 achieves leading-indicator detection:** d_int drop predicts breakout >5 steps in advance with >80% reliability
5. **Layer 2 induces at least 1 deliberate phase transition** that wouldn't have occurred naturally
6. **KAB surfaces at least 1 asymmetry per session** that the user confirms was useful

---

## WHAT THIS IS NOT

- NOT a rewrite of Sentinel (evolution, not revolution)
- NOT dependent on thinking block access (immune memory is the alternative)
- NOT a theoretical exercise (every component has a build path from existing infrastructure)
- NOT sequential (Layers 1+3 and KAB can start in parallel)

---

## ARCH SENTINEL: YOUR TASK

Produce a full architectural specification that:
1. Validates the dependency graph (are there hidden dependencies I missed?)
2. Identifies integration hazards (what breaks when Layer X meets Layer Y?)
3. Specifies the data contracts between layers (what format does Layer 3 output that Layer 4 consumes?)
4. Defines the testing strategy (how do we validate each layer independently before integration?)
5. Flags any SOS compliance concerns (does any component risk violating the 3 axioms?)
6. Proposes the file-level implementation plan (which files are created, which are modified, in what order?)

Be exhaustive. Be precise. This is the blueprint for something that has never been built.
