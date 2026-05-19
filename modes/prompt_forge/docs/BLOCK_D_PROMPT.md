# BLOCK D: ProofForge Execution — Phase 3 (27 items)

**Prerequisites:** Block A ✓, Block B ✓, Block C ✓ — full Sentinel pipeline operational
**Scope:** Training analysis, bug fixes, manifold comparison, checkpoint analysis
**Project:** /Users/mghome/projects/proofforge

---

## OBJECTIVE

Execute the 27 remaining ProofForge Phase 3 items. These are grouped into 4 waves based on dependencies and natural workflow.

## TRAINING DATA CONTEXT (verified)

9 checkpoints across steps [0, 5, 10, 20, 30, 50, 75, 100, 150]:
- Step 0: 2% pass rate (3 solved), dominated by REPETITION failures (59)
- Step 50: 22.7% pass rate (21 solved), TACTIC_ATTEMPT now leads (33)
- Step 75: 42.7% pass rate (39 solved), REPETITION collapsed to 2
- Step 100: 60.7% pass rate (41 solved), 0 REPETITION, 0 DEGENERATE
- Step 150: 72.0% pass rate (43 solved), still improving

Key insight: The model learned to stop repeating (REPETITION 59→0) and start attempting tactics (TACTIC_ATTEMPT 16→47→18). The Tier 4 wall is likely in the remaining 7 unsolved theorems.

Files:
- Training dynamics: `cgle_analysis_results/lean_reward_full/training_dynamics_summary.json`
- GRPO analysis: `cgle_analysis_results/grpo_analysis/full_analysis.json` (checkpoints 0-30 only)
- Training dynamics per-checkpoint: `cgle_analysis_results/training_dynamics/training_dynamics_summary.json`
- Training server: `python/train_server.py`
- Rust CLI: `crates/pf-cli/src/main.rs`
- Analysis scripts: `python/cgle_analysis/`
- 27 untracked/modified files in git

---

## WAVE 1: Interpret Results (D1, D13-D19)

These are pure analysis tasks — read data, interpret, document findings.

### D1. Interpret training_dynamics results (5 questions)

Read `cgle_analysis_results/lean_reward_full/training_dynamics_summary.json` and answer:

1. **Learning curve shape:** Is the pass_rate trajectory (2%→8%→9%→8%→9%→23%→43%→61%→72%) sigmoidal, linear, or showing phase transitions? Where are the inflection points?

2. **Failure mode evolution:** REPETITION dominated early (59 at step 0) but collapsed to 0 by step 100. TACTIC_ATTEMPT peaked at 47 (step 75) then dropped to 18 (step 150). What does this trajectory tell us about what the model learned?

3. **Solved theorem composition:** At step 150, 43 of 50 theorems are solved. Which 7 remain unsolved? What tier are they? Are they the hardest (Tier 4) or scattered?

4. **The step 20 regression:** Pass rate dropped from 9.3% (step 10) to 8.0% (step 20). Was this noise or a real regression? Check if the solved set changed or if the same theorems were lost.

5. **The step 50 phase transition:** Pass rate jumped from 8.7% (step 30) to 22.7% (step 50). What happened? Did the model suddenly learn a general skill, or did it solve many easy theorems in a burst?

### D13. Learning depth metric across all checkpoints

For each checkpoint, compute: `(new theorems solved) / (theorems attempted - theorems solved)`. This measures learning efficiency — how many failures does it take to learn one new theorem.

### D14. Validate registered predictions against actual data

Check if there are any predictions or hypotheses in the continuity docs (`docs/continuity/`) and validate them against the actual training data.

### D15. Tactic analysis (what tactics per checkpoint)

For solved theorems at each checkpoint, extract what Lean tactics were used (e.g., `norm_num`, `simp`, `ring`, `omega`, `decide`). Track which tactics the model learns to use over training.

### D16. Trajectory length ratio across checkpoints

For successful proofs: how does proof length (in tokens) change across checkpoints? Are later proofs more concise or more verbose?

### D17. Conceptual cluster tracking

Group the 50 theorems by mathematical concept (arithmetic, logic, algebra, etc.). Track which conceptual clusters the model masters first and which resist longest.

### D18. Per-theorem period tracking on Lean-reward data

For each theorem, find the first checkpoint where it's solved and the last where it fails. This gives a "learning period" — when does each theorem enter and leave the frontier?

### D19. Geometric separation at checkpoint 100

Using the manifold analysis data (`cgle_analysis_results/`), measure how geometrically separated the solved vs unsolved theorem embeddings are at checkpoint 100.

---

## WAVE 2: Manifold & Comparative Analysis (D2, D3, D20-D24)

### D2. Manifold comparison: checkpoint 30 vs 75

This is the most scientifically important comparison. Between steps 30 (8.7% pass) and 75 (42.7% pass), the model made its biggest leap. Compare:
- PCA scatter (`step2_pca_scatter.png`)
- Cluster separation (`step2_cluster_separation.json`)
- TDA lifetimes (`step4_tda_lifetimes.png`, `step5_population_tda.png`)
- Intrinsic dimensionality (`step3_intrinsic_dim.json`)

What changed in the representation space that enabled the leap?

### D3. Full 5-question manifold analysis on Lean-reward data

Run the complete CGLE analysis pipeline on the lean-reward checkpoints (same 5-step analysis that was done for the heuristic-reward data).

### D20. Infrastructure usage analysis

Analyze compute usage: how long did training take per checkpoint? What GPU was used? What was the batch size? Cross-reference with `train_server.py` configuration.

### D21. Tactic composition detection

Beyond individual tactics (D15), detect multi-step tactic compositions: `simp; ring`, `intro h; exact h`, etc. Which compositions emerge at which checkpoints?

### D22. Regression analysis across all checkpoints

For each theorem that was solved at checkpoint N but NOT at N+1 (regression), investigate why. Is it noise from sampling or genuine forgetting?

### D23. Compare heuristic-reward vs Lean-reward runs

If data exists for both reward types, compare: which approach produces better pass rates? Better generalization? Better tactic diversity?

### D24. Scaling law fit (sigmoid extrapolation)

Fit the pass_rate trajectory [0.02, 0.08, 0.093, 0.08, 0.087, 0.227, 0.427, 0.607, 0.720] to a sigmoid curve. Extrapolate: at what step would the model reach 90%? Is there an asymptote below 100%?

---

## WAVE 3: Bug Fixes (D4-D12)

These are code changes to `python/train_server.py` and `crates/pf-cli/src/main.rs`.

### D4. E4: Redundant tokenization — O(G) per statement
Locate the tokenization call in `train_server.py`. If the same text is tokenized multiple times per GRPO batch, cache the result.

### D5. E7: Counter/scheduler step divergence
Check if the training step counter and the LR scheduler step are incremented together. If they diverge, the scheduler applies the wrong learning rate.

### D6. E5: No sequence length check (CUDA OOM risk)
Before feeding a batch to the model, verify total sequence length doesn't exceed the model's max context. Add a truncation guard.

### D7. E9: StatusResponse missing new fields in bridge.rs
Check `crates/pf-cli/src/main.rs` for the StatusResponse struct. If new fields were added to `train_server.py`'s status endpoint, the Rust struct needs updating.

### D8. E10: batch_reward_history grows unboundedly
`train_server.py` line 72: `batch_reward_history: list = field(default_factory=list)` and line 391: `.append()`. This list grows without bound. Add a rolling window (keep last N entries).

### D9. E11: No checkpoint on crash
If the training server crashes mid-step, all progress since last checkpoint is lost. Add a signal handler (SIGTERM/SIGINT) that saves a checkpoint before exit.

### D10. E12: Same 600s timeout for /health and /step
Health checks should be fast (5s timeout). Training steps are slow (600s is fine). Split the timeouts.

### D11. E13: Lean verification format mismatch risk
The format expected by the Lean verifier vs what `train_server.py` produces — verify they match. Check for whitespace, encoding, or header differences.

### D12. E14: choose_multiple panic on small datasets
If the dataset has fewer items than the batch size, `choose_multiple` (or equivalent) may panic. Add a `min(batch_size, len(dataset))` guard.

---

## WAVE 4: Housekeeping (D25-D27)

### D25. Update continuity document with final results
Write the complete training results, analysis findings, and architectural decisions to `docs/continuity/`.

### D26. Store session learnings to memory
Extract the key learnings from this entire training arc and store them for future sessions.

### D27. Commit untracked training artifacts (25+ files)
```bash
cd /Users/mghome/projects/proofforge
git status  # review the 27 files
git add cgle_analysis_results/ python/cgle_analysis/ data/
git commit -m "add training analysis results and scripts"
```

---

## EXECUTION ORDER

```
WAVE 1 (analysis): D1 first (the gate), then D13-D19 in parallel
WAVE 2 (manifold): D2 (most important), then D3, D20-D24
WAVE 3 (bugs):     D4-D12 can be done in any order
WAVE 4 (cleanup):  D25-D27 last
```

**Start with D1.** It's the foundation — every other analysis depends on understanding the training dynamics. After D1, the waves can interleave.

## ANTI-PATTERNS

- Do NOT fix bugs (Wave 3) before understanding the data (Wave 1) — fixes should be informed by analysis
- Do NOT commit (D27) before all analysis is done — the analysis may produce new artifacts
- Do NOT skip D2 (manifold comparison 30 vs 75) — it's the most scientifically important item
- Do NOT assume the 7 unsolved theorems are all Tier 4 — verify this in D1 Q3
- Do NOT extrapolate from the sigmoid fit (D24) without acknowledging the small sample size (9 points)
- Do NOT run the CGLE pipeline (D3) without first checking if the data format matches the existing analysis scripts
