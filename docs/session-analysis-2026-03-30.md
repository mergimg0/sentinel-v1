# Sentinel Coach: Session Analysis — 2026-03-30

**Session span**: 02:20 - 17:00 UTC (~15 hours, ~18 min active implementation)
**Terminals active**: 10 Claude instances (4 Sentinel modes, proofforge main, forgestream, others)
**Commits produced**: sentinel Phase 0+1 auto-routing, proofforge E1-E6 fixes

---

## 1. What Was Discovered

### GRPO Orbit: Three-Attractor Regime

The GRPO evaluator transitioned from monotonic crawl (0.007 to 0.009 over 16 iterations) to oscillation between three distinct energy levels:

| Level | Evaluator | Trigger Pattern |
|-------|-----------|-----------------|
| Baseline | ~0.009 | Correction turns, neutral continuation |
| Moderate | ~0.342 | Task completion without correction |
| Peak | ~0.676 | High-quality completion or enthusiastic follow-up |

This emerged at iteration 17 and persisted through iteration 24. The peak at 0.676 (iteration 20) is the highest evaluator score ever recorded. This oscillation pattern mirrors Pattern 6 from the ProofForge training data (convex-then-concave improvement with phase transitions).

**Key finding**: The convergence gap for Orange Team and Insight Miner dropped from 0.990 to 0.657 -- a 33% improvement -- while Prompt Forge gap remained at 0.991. This means OT and IM are closer to weight updates than PF. The gap narrowing without weight movement is the Sentinel analog of Pattern 7: "running reward average leads pass rate by 10-20 steps."

### Scoring Signal Contamination

Two sources of noise were corrupting GRPO reward signal:

1. **Re-send false positives**: The Stub 2 prompt was sent 3x across sessions. The 2nd send (identical text) was scored as user_correction=True because the spec body contained the word "instead", matching SOFT_CORRECTION_PATTERNS. This inflated the correction:completion ratio to 3:1.

2. **Cross-project contamination**: ForgeStream events (meeting prep, audio processing) were processed by proofforge GRPO weights because both projects shared the global daemon state. The 0.676 peak at iteration 20 was likely a ForgeStream completion scored with proofforge weights.

Both are now fixed: scoring denoising (re-send detection + correction window) and per-project state routing.

### Insight Adoption Rate: Zero

Across all proofforge sessions observed (6 sessions, 8 turns, ~18 min active work), zero curated insights were adopted. The injection pipeline exists and works (auto-injections for file context did land), but mode-generated insights never reached the working terminal because:
- Mode terminals generate insights only when manually prompted
- No auto-routing from daemon-side analysis existed
- The user hand-carried insights by copy-pasting between terminals

This is the critical bottleneck. GRPO cannot learn which insights are valuable without adoption/dismissal signal. Auto-routing (now implemented) closes this gap.

---

## 2. Cross-Referential Analysis: ProofForge Training Dynamics to Sentinel Dynamics

The ProofForge GRPO training produced 12 structural patterns and 6 anomalies. Many map directly to Sentinel system dynamics:

### Direct Isomorphisms

| Training Pattern | Sentinel Equivalent | Implication |
|-----------------|---------------------|-------------|
| Three-phase dynamics (disruption, accumulation, breakout) | Mode weight evolution under GRPO | Expect early instability when auto-routing activates, then rapid improvement |
| Infrastructure learning (simp enables 7 theorems at once) | Cross-mode knowledge is shared infrastructure | When one mode discovers a useful pattern, propagate to all modes |
| Forgetting before consolidation | Periodic weight perturbation | Temporary regression is a feature, not a bug -- it enables reorganization |
| Temperature migration (T=1.2 to all) | Insight confidence narrowing | Discoveries start fragile (high-temp only), become robust through adoption |
| Tier 4 wall (individual tactics, composition fails) | Mode isolation wall | Individual modes excellent, composition absent -- auto-routing IS the composition mechanism |
| Self-accelerating loop (above 15% success is self-sustaining) | Injection, adoption, GRPO reward, better injection | Below ~15% adoption rate, GRPO cannot learn. Auto-routing is the critical mass crossing |
| Gradient saturation (solved theorems give zero advantage) | Diminishing returns when insights always adopted | Token Economist should detect when a mode's insights become redundant |
| Running reward leads pass rate by 10-20 steps | Evaluator climbing while weights unchanged | Already observed: convergence gap dropped 33% before any weight update |
| group_size=8 worked (vs literature 32-64) | Small perturbation count works | GRPO_PERTURBATIONS=10 is sufficient because infrastructure sharing amplifies signal density |

### The Meta-Pattern

Both systems exhibit the same underlying mechanism: infrastructure learning creates superlinear returns in domains with shared structure. For ProofForge, learning simp unlocks all simp-solvable theorems simultaneously. For Sentinel, learning that "specificity matters" (PF weight 0.267) benefits all modes that generate insights requiring specificity.

### Prediction: Sentinel Breakout Timeline

Based on the training curve (2% to 8% plateau for 25 steps, then breakout to 23% at step 50):
- Turns 1-10 after auto-routing: Disruption phase. Some injections irrelevant. Adoption rate ~10-20%.
- Turns 10-30: Accumulation. GRPO learns which injections land. Context libraries grow.
- Turns 30+: Breakout. Multiple modes simultaneously produce adopted insights.

Leading indicator to watch: evaluator scores climbing from 0.009 to 0.02+ during accumulation means breakout is imminent.

---

## 3. Mode Terminal Findings (from backlog consumption)

### Insight Miner: Three Things Nobody Else Caught

1. The user is the bottleneck, not the modes. All modes can run concurrently, but cross-pollination requires manual copy-paste. Auto-routing eliminates the ~5-10 min latency.

2. "ultrathink" is a resource allocation signal, not a prompt modifier. Used before high-stakes decisions. Could become a first-class Sentinel signal for "architecturally significant turn."

3. Orange Team is a framing engine, not just a bug-finder. The user adopted OT conceptual vocabulary ("Verification Honesty and Naming Clarity") for their own reasoning. OT shapes how the user thinks about the system.

### Prompt Forge: Prompt Category Distribution

| Category | Count | % | Pattern |
|----------|-------|---|---------|
| Meta/Sentinel questions | 14 | 33% | "how does X work?" |
| Vague actions | 10 | 24% | "fix the bug" |
| Questions (no context) | 9 | 21% | Single-sentence |
| Delegation | 3 | 7% | "take a look at X" |
| Megaprompts | 2 | 5% | ONLY prompts with clean outcomes |
| Commit/push | 2 | 5% | Mechanical ops |

Key finding: 70% of prompts have zero constraints, 72% have no success criteria. The 2 megaprompts (Stub 2 v2 and v3) produced all the verifiable code changes. Everything else was conversation.

### Prompt Forge: Enhancement Templates

Based on GRPO weights (specificity=0.267, examples=0.216, anti_patterns=0.215):

Template 1 -- Vague to Specific:
  BEFORE: "fix the auth bug"
  AFTER: "Fix [symptom] in [file:function]. Expected: [Y]. Read first, fix ONLY [scope]. Verify: [check]."

Template 2 -- Status Query to Targeted:
  BEFORE: "give me an update"
  AFTER: "Read [specific log/file]. Report: (1) [metric], (2) [metric], (3) [violations]. Compare against [baseline]."

Template 3 -- Cross-terminal paste to Structured handoff:
  BEFORE: "[paste from other terminal]"
  AFTER: "[mode] reported: [paste]. Cross-reference against [files]. For each: valid? addressed? fix?"

Template 4 -- Broadcast to Mode-specific:
  BEFORE (to all modes): "do a live listen analysis"
  AFTER: Each mode gets a distinct prompt scoped to its specialty.

### Orange Team: 14 ProofForge Findings (E1-E14)

3 CRITICAL (E1-E3, now fixed), 4 WARNING (E4-E7), 7 INFO (E8-E14). Most impactful: E1 (dropout during eval) -- 2-line fix eliminating 5% stochastic noise from SOS monotone verification signal.

---

## 4. Implementation Delivered

### Sentinel Phase 0+1: Auto-Routing (485 lines, 6 files + 1 new)

| Component | What It Does |
|-----------|-------------|
| adversarial.py (220 lines, NEW) | 8 Orange Team rules fire on Edit/Write events at wire speed |
| heuristics.py (69 to 193 lines) | 4 Prompt Forge rules + Idea Reactor stuck detection + Token Economist waste detection |
| scoring.py (+12 lines) | Re-send detection (similarity above 0.8) + correction window (first 200 chars) |
| state.py (+46 lines) | Cursor system: read_events_since, save_cursor, load_cursor, events.jsonl touch |
| daemon.py (+168 lines) | OT+TE in post_tool, IR in user_prompt, /consume endpoint, priority ranking via Meta-GRPO |

144 tests passing.

### ProofForge E1-E3+E6 (80 insertions, 24 deletions)

| Fix | Lines | Impact |
|-----|-------|--------|
| E1: model.eval() in _generate_proofs | +10 | SOS evaluator noise eliminated |
| E2: /load reinitializes optimizer/scheduler/model_loaded | +20 | Dead-tensor training fixed |
| E3: Configurable max_training_steps + /configure endpoint | +40 | Silent LR death fixed |
| E6: host 127.0.0.1 | +1 | Network exposure fixed |

---

## 5. The Oscillating Partner Design (Phase 2 Preview)

From training dynamics Pattern 4 (forgetting before consolidation) and Anomaly 2 (non-monotone path consistent with stochastic SOS):

Concept: Each mode gets a GRPO sigma that oscillates on a cycle:
- Disruption (high sigma, 2 iterations): Weights destabilize, explore new configurations
- Accumulation (low sigma, 3 iterations): Weights stabilize near new configuration
- Breakout (normal sigma, 3 iterations): Convergence with infrastructure learning

Cross-mode verification: When a mode generates an insight, other modes cross-check via weight-vector proxy. Orange Team finding + Arch Sentinel agreement = boosted confidence. Orange Team finding + Idea Reactor alternative = reduced confidence. This creates a higher-order gradient: not just "was this insight good?" but "was the process that produced it good?"

---

## 6. Outstanding Items

### Sentinel
- Daemon restart needed to activate new code
- Per-project state populates on first event after restart
- Phase 2 (oscillation, cross-verification) not started
- Arch Sentinel mode needs CLAUDE.md integration test

### ProofForge
- 17 outstanding analysis items (training_dynamics on all 9 checkpoints highest priority)
- E4-E7 (WARNING level) not yet fixed
- E8-E14 (INFO level) not yet fixed
- Untracked training artifacts need git add (25+ files)
- Round 3 training with Level 1-2 curriculum not started

---

## 7. Megaprompt Effectiveness: E1-E3 as Case Study

The E1-E3 megaprompt was the first prompt drafted with full GRPO weight awareness:
- Specificity (0.267): Named every file, function, line number
- Examples (0.216): Showed current code blocks and fix code blocks
- Anti-patterns (0.215): Every fix had a "Do NOT" section

Result: Single-turn clean implementation. 4 edits + 6 verification bash calls. Zero corrections. Zero re-sends. This is the first zero-correction implementation turn in the proofforge session history.

Compare to Stub 2 v1 (rejected, re-sent) and v2 (committed but required v3 follow-up). The GRPO-calibrated megaprompt format eliminated the correction cycle entirely.

Recommendation: All future implementation prompts should follow this format. Prompt Forge should generate this structure automatically when it detects an implementation prompt with action words.

---

## 8. Orange Team Post-Fix Observation

After the E1-E3 commit, Orange Team flagged one residual on the new /configure endpoint:

The scheduler recreation in /configure uses num_warmup_steps=0 (correct for mid-training), but it creates a fresh cosine schedule from the current position. The LR jumps to the peak of the NEW cosine curve, then decays over the remaining steps. This is a discontinuity -- not a bug (the fresh schedule is intentional) but could surprise users expecting smooth continuation. Acceptable for a single-user research server since the endpoint is localhost-only.

This is a good example of Orange Team working as intended: the fix was applied, OT reviewed the fix, found a non-blocking observation, flagged it for documentation. The observation loop is closing.
