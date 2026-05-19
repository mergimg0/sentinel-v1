# BLOCKS E, F, G: Oscillation, Structural Fixes, Mode Terminal Tasks

**Prerequisites:** Blocks A-D complete (commit a3c6537, 50 files, +16,690 lines)
**Execution order:** E and F are sequential (F depends on E concepts). G runs in parallel via mode terminals.

---

## BLOCK E: Phase 2 — Oscillation (Sentinel GRPO improvements)

These modify `~/.claude/sentinel/grpo.py`, `~/.claude/sentinel/meta_grpo.py`, `~/.claude/sentinel/config.py`, and `~/.claude/sentinel/daemon.py`.

### Current GRPO State (verified)
- Project GRPO: iteration 14, convergence_gap 0.4053
- Sigma: fixed at 0.05 (config.py line 22)
- Perturbations: 10 per tune cycle
- Blend ratio: 70/30
- The tune() method in grpo.py (line 53) generates random perturbations, scores them, accepts only if monotone improvement

### E1 — Oscillating GRPO sigma (disruption/accumulation/breakout cycle)

**File:** `~/.claude/sentinel/grpo.py` + `~/.claude/sentinel/config.py`

The sigma (perturbation strength) is currently fixed at 0.05. Implement a 3-phase oscillating cycle:

1. **Accumulation** (sigma=0.02): Small perturbations, fine-tuning around current optimum. Runs for N iterations.
2. **Disruption** (sigma=0.15): Large perturbations, escape local optima. Runs for M iterations.
3. **Breakout** (sigma=0.05): Medium perturbations, consolidate any improvements found during disruption.

Implementation:
```python
# In config.py:
GRPO_SIGMA_ACCUMULATE = 0.02
GRPO_SIGMA_DISRUPT = 0.15
GRPO_SIGMA_BREAKOUT = 0.05
GRPO_CYCLE_LENGTH = 10  # iterations per phase

# In grpo.py tune():
def _get_sigma(self, sos) -> float:
    """Oscillating sigma based on iteration phase."""
    cycle_pos = sos.iteration % (3 * config.GRPO_CYCLE_LENGTH)
    if cycle_pos < config.GRPO_CYCLE_LENGTH:
        return config.GRPO_SIGMA_ACCUMULATE  # Phase 1: fine-tune
    elif cycle_pos < 2 * config.GRPO_CYCLE_LENGTH:
        return config.GRPO_SIGMA_DISRUPT  # Phase 2: explore
    else:
        return config.GRPO_SIGMA_BREAKOUT  # Phase 3: consolidate
```

Replace the fixed `sigma=config.GRPO_SIGMA` at line 66 with `sigma=self._get_sigma(sos)`.

Add to SOS state: `current_phase: str` field for observability.

### E2 — Cross-mode verification via weight-vector proxy

**File:** `~/.claude/sentinel/meta_grpo.py`

When two modes produce contradictory injections (e.g., orange_team says "this is dangerous" while prompt_forge says "simplify further"), the system has no arbitration mechanism.

Implement weight-vector cosine similarity as an interference detector:
```python
def detect_interference(self, mode_a: str, mode_b: str) -> float:
    """Cosine similarity between mode weight vectors.
    High similarity = aligned. Low = potentially contradictory."""
    # Already exists at meta_grpo.py line 136 — check if functional
```

This method already exists. Verify it works, then wire it into the injection priority ranking in daemon.py. If two modes have similarity < 0.5 and both queue injections, suppress the lower-priority one.

### E3 — Temperature-based insight confidence (Stage 1/2/3)

**File:** `~/.claude/sentinel/config.py` + `~/.claude/sentinel/daemon.py`

Sentinel's confidence in its own injections should vary based on how much data it has:

- **Stage 1 (cold start, <10 interactions):** Conservative. Confidence *= 0.7. Only inject at >=0.95 base confidence.
- **Stage 2 (warming, 10-50 interactions):** Normal. Confidence unchanged. Standard thresholds.
- **Stage 3 (converged, >50 interactions, gap <0.3):** Aggressive. Confidence *= 1.1 (cap 0.99). Auto-inject more freely.

Wire into the injection pipeline in daemon.py's user_prompt handler, where candidates are built.

```python
def _confidence_stage(state) -> tuple[str, float]:
    """Determine confidence stage from interaction count and convergence."""
    turns = state._turn_count
    gap = state.load_sos("prompt_forge").convergence_gap
    if turns < 10:
        return "cold", 0.7
    elif turns > 50 and gap < 0.3:
        return "converged", 1.1
    else:
        return "warming", 1.0
```

### E4 — Mode consumption scheduling via daemon background task

**File:** `~/.claude/sentinel/daemon.py`

The daemon already has a lifespan background task for autoresearch (lines 147-190). Add a second background task that monitors queue depths and triggers mode consumption.

This complements Block B's bash consumption loop (which runs in mode terminals) with a daemon-side scheduler that can coordinate across modes:

```python
async def consumption_scheduler():
    """Background task: check queue depths, prioritize which modes consume next."""
    while True:
        await asyncio.sleep(120)  # Check every 2 minutes
        for mode in config.ALL_MODES:
            for project_path in registry:
                s = get_or_create_project(project_path)[0]
                depth = s.queue_depth(mode)
                if depth > 20:
                    # Log recommendation — actual consumption happens via bash loops
                    log_event(s.state_dir / "event_log.jsonl", "consumption_recommended", {
                        "mode": mode,
                        "depth": depth,
                        "project": config.project_id(project_path),
                    })
```

This is advisory — it logs recommendations, it does NOT trigger claude --continue. The bash loops from Block B handle actual execution.

---

## BLOCK F: Structural Fixes (ProofForge training infrastructure)

These modify `/Users/mghome/projects/proofforge/python/train_server.py` and Rust crates.

### F1 — Wire KL penalty into _grpo_step()

**File:** `python/train_server.py`

Line 307 says "KL divergence is NOT computed here — deferred to future iteration." Line 57 has `kl_beta: float = 0.01` already in config. Time to wire it.

Implementation requires a reference model (frozen copy of the initial policy):
```python
# At model load time (around line 103):
ref_model = None  # frozen reference for KL

def _load_model(config):
    global model, ref_model, tokenizer, optimizer, scheduler
    # ... existing model loading ...
    # Freeze a reference copy for KL
    import copy
    ref_model = copy.deepcopy(model)
    for p in ref_model.parameters():
        p.requires_grad = False

# In _grpo_step, after computing log_prob (around line 333):
    with torch.no_grad():
        ref_log_prob = compute_completion_log_prob(ref_model, tokenizer, prompt, comp_ids, prompt_ids=prompt_ids)
    kl = log_prob - ref_log_prob  # KL divergence estimate
    total_loss = total_loss + (-adv * log_prob + config.kl_beta * kl)
```

WARNING: This doubles memory usage (two copies of the 7B model). If running on a single H100 SXM (80GB), this should fit (7B LoRA ~ 15GB x 2 = 30GB + activations). Verify before deploying.

### F2 — Make SOS verify_sos_step() actionable

**File:** `crates/pf-core/src/grpo.rs` and `crates/pf-cli/src/main.rs`

`verify_sos_step()` (grpo.rs:111) returns a `SOSVerification` struct. In main.rs line 220, `sos_ok` is checked but only logged. If SOS verification fails (non-monotone step), reduce learning rate:

```rust
// In main.rs, after verify_sos_step:
if !sos_ok {
    // Reduce LR by 50% on SOS violation
    let new_lr = current_lr * 0.5;
    bridge.configure(&serde_json::json!({"lr": new_lr}))?;
    tracing::warn!("SOS violation at step {}: reducing LR to {}", step, new_lr);
}
```

Also add a `/configure` endpoint to train_server.py that accepts `{"lr": float}` and updates the optimizer.

### F3 — Wire ProofMemory into Python training loop

**File:** `python/train_server.py` + `crates/pf-agents/src/adaptive.rs`

ProofMemory (pf-core/src/memory.rs) stores verified proofs as few-shot examples. The adaptive agent uses `ProofMemorySnapshot::from_memory()` to build few-shot prompts.

Currently, `_generate_proofs` uses a fixed `PROOF_PROMPT_TEMPLATE`. Wire in few-shot examples:

1. Add a `/memory` endpoint to train_server.py that returns ProofMemory as JSON
2. In `_generate_proofs`, prepend few-shot examples:
   ```python
   few_shot = get_few_shot_examples(stmt, k=3)
   prompt = few_shot + PROOF_PROMPT_TEMPLATE.format(statement=stmt)
   ```
3. The Rust side already has the ProofMemory infrastructure — expose it via the bridge

### F4 — Fix as_any_mut() dispatch (ProofMemory never reads)

**File:** `crates/pf-core/src/memory.rs` or the trait implementation

The bug: ProofMemory's `as_any_mut()` downcast fails silently, so the adaptive agent never gets memory access. Trace the trait chain:
1. Find where ProofMemory implements the trait with `as_any_mut()`
2. Check if the downcast type matches what the caller expects
3. Fix the dispatch so `ProofMemorySnapshot::from_memory()` actually receives data

### F5 — Round 3 training with Level 1-2 curriculum

**File:** `/Users/mghome/projects/proofforge/data/theorems_level1_2.json` (EXISTS)

This is the culmination. D24 sigmoid asymptote at 75% confirms the current curriculum is exhausted. Round 3 needs:

1. Level 1-2 theorems teaching tactic composition (especially `cases`, `omega`, `le_antisymm`)
2. Curriculum mixing: interleave easy (solved) theorems with new hard ones
3. ProofMemory few-shot (F3) to give examples of new tactics
4. KL penalty (F1) to prevent catastrophic forgetting
5. SOS enforcement (F2) to reduce LR on regression

F5 depends on F1-F4 being complete.

---

## BLOCK G: Mode Terminal Tasks (parallel, ongoing)

These are injected into mode terminals via the Sentinel pipeline. Can start immediately.

### G1 — Orange Team: review D4-D12 fixes
Review the 9 bug fixes from Wave 3. Are they correct? Edge cases missed? Generate follow-up findings.

### G2 — Prompt Forge: shift to execution monitoring
Megaprompts are done. Monitor execution quality, generate improvement suggestions for E and F.

### G3 — Insight Miner: extract 12 patterns + 6 anomalies
From D1-D24: two-phase learning, simp dominance, flickerer stabilization, Nat successor generalization, step 20 regression, pf_t3_09 instability, heuristic reward uselessness, prediction failure.

### G4 — Idea Reactor: propose Tier 4 wall alternatives
The 7 unsolved need `cases`, `omega`, `le_antisymm`. Propose curriculum designs, reward shaping, proof decomposition strategies.

### G5 — Arch Sentinel: review 3 disconnected combinations
ProofMemory + SOS enforcement + ExecutionTranslator exist but aren't wired. Propose the integration plan.

### G6 — Token Economist: baseline waste metrics
Measure per-session: file re-reads, tool call ratio, wasteful patterns.

---

## EXECUTION ORDER

```
IMMEDIATE:  G1-G6 (inject into mode terminals — they work in parallel)
SEQUENTIAL: E1 -> E2 -> E3 -> E4 (each builds on the previous)
AFTER E:    F1 -> F2 -> F3 -> F4 -> F5 (strict dependency chain)
```

E and F run in the proofforge terminal. G runs in the 7 mode terminals.

## ANTI-PATTERNS

- Do NOT start F1 (KL penalty) before E1-E4 — oscillating sigma affects KL interaction
- Do NOT start F5 (Round 3) before F1-F4 — depends on all structural fixes
- Do NOT combine E and F into one session — E modifies Sentinel, F modifies ProofForge
- Do NOT hardcode oscillation cycle length — make configurable, start with 10
- Do NOT deploy KL penalty without checking GPU memory (7B x 2 = ~30GB)
- Do NOT skip F2 before F5 — training without SOS enforcement risks catastrophic regression
