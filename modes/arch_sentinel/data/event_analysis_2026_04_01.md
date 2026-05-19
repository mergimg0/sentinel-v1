# Arch Sentinel Event Analysis — 2026-04-01

Consumed last 20 events per project queue (proofforge 702 total, forgestream 357 total).

---

## DECISIONS (7 extracted)

### D1. Settings.json bifurcation problem identified
**Source**: proofforge session 7660359e, 23:16 UTC, 2026-03-31
**Finding**: One `~/.claude/settings.json` serves both interactive sessions (14 plugins, 36 hooks, 150+ skills) and autonomous agent invocations. Three sentinel modes cross-analyzed this before the session began editing daemon.py/state.py/start.sh.
**Decision**: Project-scoped context isolation.

### D2. Cursor-based event consumption
**Source**: proofforge, state.py:207-243
**Finding**: Added `read_events_since()`, `save_cursor()`, `load_cursor()` — each mode maintains a `cursor.json` with the last consumed `event_id`. Replaces "tail -N" consumption with deterministic cursor tracking.
**Implication**: Independent consumption rates per mode.

### D3. Bearer token authentication
**Source**: proofforge, start.sh:54-61
**Finding**: Daemon generates a token at startup → `~/.claude/state/sentinel/daemon-token`. All hook URLs include `?_token=` query param. Hooks JSON template uses placeholder substitution.
**Decision**: Security hardening (R1/R2 references throughout state.py).

### D4. Noise budget hard limits
**Source**: config.py:41-48, response to £90 token cost incident (session 8451a269, 16:08)
**Values**: max 1 auto-inject/turn, max 3 curated/turn, max 500 tokens/turn, max 5000 tokens/session, cooldown=5 after dismissals, auto-inject confidence floor=0.90 for coach/token_economist.

### D5. Oscillating GRPO sigma
**Source**: config.py:27-30
**Finding**: 3-phase cycle: accumulate (σ=0.02 fine-tune), disrupt (σ=0.15 escape local optima), breakout (σ=0.05 consolidate). 10 iterations per phase.
**Replaces**: Static σ=0.05.

### D6. Unified monolithic specification pattern
**Source**: forgestream session e7690877, 04:01-04:08 UTC
**Finding**: 5 sentinel modes produce independent research documents → main terminal synthesizes into one self-contained spec (`v0v1_unified_specification.md`).
**Decision**: "Only document Mergim needs to read." No cross-referencing. Single source of truth from multi-agent research.

### D7. Watch target validation
**Source**: start.sh:466-472
**Finding**: `watch_project()` validates target is a git repo (or `--force` override).
**Reason**: "Watching non-repo directories (especially ~) causes cross-project hook bleeding."

---

## PATTERNS (6 extracted)

### P1. Hot-path self-evidence
daemon.py was Read 11 times in 7 minutes during session 7660359e. This is exactly the pattern `extraction.py:detect_hot_path()` is designed to catch (3+ reads of same file in 20 events). The system generates the evidence it's built to detect. ✓ VERIFIED at extraction.py:20-37.

### P2. Double-read token waste in synthesis
Forgestream session reads 4 sentinel outputs at 04:03:22-35, then reads the SAME 4 files again at 04:03:46-04:25 (market_intelligence, algorithm_rd, risk_assessment, gtm_strategy). ~8 redundant file reads. Files didn't change between reads — context window eviction problem.
**Token economist injection candidate. Confidence: 0.88.**

### P3. Write-create vs Edit-refine workflow shapes
Forgestream uses Write for new artifacts (pyannote_diarize.py, enriched_synthesis.py, meeting analysis, unified spec). Proofforge uses Edit for infrastructure refinement (daemon.py 5 edits, start.sh 6 edits, state.py 2 edits). Tool frequency: proofforge Edit:119, Write:14 (8.5x edit-heavy).

### P4. Bash-heavy diagnostic mode
Session 8451a269 ran 18 Bash commands in 2 minutes investigating token consumption. Zero Read/Edit/Write — pure system introspection. Distinct session archetype (diagnostic burst) vs coding archetypes.

### P5. Task notifications → immediate STOP
Two task-notification events in forgestream (02:29:44, 02:29:46) followed by STOP at 02:29:54. Task results arrive, session immediately terminates. Either task outputs were consumed and work was done, or notifications trigger premature session exit.

### P6. Atomic write consistency
Both `state.py._atomic_write()` and `start.sh`'s Python scripts use: write to `.tmp` → `os.rename()`. File permission hardening (0o700 dirs, 0o600 files) throughout. Consistent defensive I/O.

---

## NOVEL IDEAS (4 extracted)

### N1. Self-referential bootstrap architecture
Session 7660359e edited daemon.py while the daemon was routing events about those edits. The arch_sentinel event queue contains events about the arch_sentinel being modified. Live feedback loop: the system observes its own evolution. Worth formalizing as a "meta-observation" layer that tracks architectural drift of sentinel infrastructure itself.

### N2. 5-agent → 1-synthesis pipeline as a general pattern
Forgestream unified spec workflow:
1. Dispatch N specialist agents (insight miner, idea reactor, orange team, arch sentinel, coach)
2. Each produces an independent research artifact
3. Coordinator reads all N artifacts + context docs
4. Produces one monolithic self-contained specification

**Parallel expertise → serial synthesis.** Each agent has domain-specific heuristics, not just different prompts.

### N3. Event-stream-only architecture analysis
`arch_sentinel_heuristics.py:detect_circular_import()` runs circular import detection using ONLY the LRU file content cache from Edit/Write events — zero filesystem access. Pure event-sourced architecture critique. Could extend to: growing function counts, increasing import depth, naming convention drift — all from events alone.

### N4. Meeting enrichment → GRPO training loop
Forgestream wired pyannote diarization (speaker identification, prosodic enrichment) on 510 claims into `enriched_synthesis.py`, then connected to the GRPO evaluator pipeline. Real-world meeting content feeds back into sentinel optimization weights. **Content-aware self-improvement loop**, distinct from structural patterns GRPO currently optimizes.

---

## Meta

- **Staleness**: All events from 2026-03-31 (within 24h). Current.
- **Queues consumed**: proofforge-079c4a (702), forgestream-fe3027 (357), stone-and-co-dashboard-29b4ca (1)
- **Analysis date**: 2026-04-01
