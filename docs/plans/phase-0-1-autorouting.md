# Phase 0+1 Implementation Plan: Auto-Routing Unlock

**Author**: Coach (meta-orchestrator analysis)
**Target**: Main sentinel terminal
**Scope**: `~/.claude/sentinel/` codebase (2,344 lines across 10 modules)
**Goal**: Transform Sentinel from passive observer to active participant

---

## Context: Why This Matters

The Sentinel system has 7 mode terminals producing excellent analysis (Orange Team found 14 bugs in ProofForge, Prompt Forge generated 5 prompt templates, Insight Miner identified meta-patterns). But **zero insights have been adopted in any real proofforge turn**. The injection pipeline exists (`pending_injections.jsonl` -> `additionalContext`) but requires human hand-carrying between terminals.

The auto-routing unlock makes insights flow automatically: daemon-side heuristic analyzers generate insights at wire speed, queue them as pending injections, and they arrive in the working terminal's next prompt via the existing `additionalContext` mechanism.

This is the Sentinel equivalent of the ProofForge Level 1-2 curriculum -- it teaches tactic composition between modes.

---

## Phase 0: Plumbing Fixes (3 tasks, unblocks everything)

### Task 0.1: Fix Per-Project Event Routing

**Problem**: Events go to global `state/sentinel/modes/*/events.jsonl` instead of `projects/proofforge-079c4a/modes/*/events.jsonl`. The per-project directory structure exists (created by commit `41641fd`) but no data flows into it.

**Root cause**: `StateManager._ensure_dirs()` creates `context_library.jsonl` but not `events.jsonl`. More importantly, the daemon creates project-scoped StateManagers via `get_or_create_project()`, but the global StateManager's event files already have content from before per-project routing was implemented. Mode terminals read the global files.

**Files to modify**:
- `state.py:_ensure_dirs()` -- Add `(mode_dir / "events.jsonl").touch(exist_ok=True)` so event files exist in project state dirs
- `state.py:_ensure_dirs()` -- Also create `event_log.jsonl` in the state_dir root
- `daemon.py:hook_user_prompt()` -- Verify that `resolve_project()` correctly routes proofforge events to the project StateManager (it should -- the registry has `/Users/mghome/projects/proofforge` and `match_project()` checks `cwd.startswith(project_path)`)

**Verification**:
```bash
# After fix, trigger an event from proofforge and check:
cat ~/.claude/state/sentinel/projects/proofforge-079c4a/modes/prompt_forge/events.jsonl | wc -l
# Should be > 0

cat ~/.claude/state/sentinel/projects/proofforge-079c4a/event_log.jsonl | wc -l
# Should be > 0
```

**What NOT to do**: Don't migrate old events from global files. They're from mixed sessions (sentinel + proofforge). Start fresh with per-project routing.

---

### Task 0.2: Fix Scoring Signal Denoising

**Problem**: The Stub 2 prompt was sent twice with identical text (04:18 and 05:27 UTC). The second send was scored as `user_correction=True` because the prompt body contains the word "instead" (in spec text), matching `SOFT_CORRECTION_PATTERNS`. This is a false positive -- a session restart isn't a correction.

**Root cause**: `scoring.py:detect_user_correction()` applies regex to the full prompt including specification content. A 860-line implementation spec will inevitably contain words like "instead", "not that", "try again" in its technical prose.

**Fix in `scoring.py`**:

1. **Re-send detection**: In `score_previous_interaction()`, BEFORE running correction detection, check if the current prompt is substantially similar to the previous:
```python
def score_previous_interaction(previous: Interaction, current_prompt: str) -> Interaction:
    # NEW: Re-send detection -- if prompts are >80% similar, treat as re-send not correction
    similarity = topic_continuity(previous.user_prompt, current_prompt)
    if similarity > 0.8:
        # Session restart or retry -- not a correction
        previous.user_correction = False
        previous.task_completed = False
        previous.response_quality = 0.5  # neutral
        return previous

    # NEW: Long prompts (>200 chars) are specifications, not corrections
    # Only check the first 200 chars for correction language
    correction_text = current_prompt[:200] if len(current_prompt) > 200 else current_prompt
    previous.user_correction = detect_user_correction(correction_text)
    # ... rest unchanged
```

2. **Add `detect_user_correction()` scope parameter**: The existing function should accept an optional `max_chars` parameter for the correction scan window.

**Test**: Add to `tests/test_scoring.py`:
```python
def test_resend_not_scored_as_correction():
    """Re-sending the same prompt should not be a correction."""
    long_spec = "# Stub 2: Wire Real Backprop\n" * 50  # ~1500 chars
    prev = Interaction(turn=1, user_prompt=long_spec)
    score_previous_interaction(prev, long_spec)
    assert prev.user_correction is False
    assert prev.response_quality == 0.5

def test_long_prompt_correction_window():
    """Correction language deep in spec body should not trigger."""
    prompt = "Implement the new auth module.\n" + ("Build the instead pattern " * 50)
    prev = Interaction(turn=1, user_prompt="fix the auth bug")
    score_previous_interaction(prev, prompt)
    # "instead" is beyond the 200-char correction window
```

---

### Task 0.3: Add Consumption Cursors

**Problem**: Mode terminals re-read entire event files (800+ events). No cursor tracking. The `/queue/{mode}` endpoint just reports total count.

**Files to modify**:
- `state.py` -- Add `read_events_since(mode, cursor_id)` and `save_cursor(mode, cursor_id)`
- `daemon.py` -- Add `POST /consume/{mode}` endpoint and modify `GET /queue/{mode}` to report unconsumed count

**New in `state.py`**:
```python
def read_events_since(self, mode: str, after_event_id: str = "") -> list[dict]:
    """Read events from a mode's queue after a given event_id."""
    events_file = self.state_dir / "modes" / mode / "events.jsonl"
    if not events_file.exists():
        return []
    events = []
    found_cursor = not bool(after_event_id)  # if no cursor, return all
    for line in events_file.read_text().strip().split("\n"):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
            if found_cursor:
                events.append(event)
            elif event.get("event_id") == after_event_id:
                found_cursor = True
        except json.JSONDecodeError:
            continue
    return events

def save_cursor(self, mode: str, event_id: str) -> None:
    """Save the last consumed event_id for a mode."""
    path = self.state_dir / "modes" / mode / "cursor.json"
    self._atomic_write(path, {
        "last_event_id": event_id,
        "ts": datetime.now(timezone.utc).isoformat(),
    })

def load_cursor(self, mode: str) -> str:
    """Load the last consumed event_id for a mode."""
    path = self.state_dir / "modes" / mode / "cursor.json"
    if not path.exists():
        return ""
    return json.loads(path.read_text()).get("last_event_id", "")
```

**New endpoint in `daemon.py`**:
```python
@app.post("/consume/{mode}")
async def consume_events(mode: str, project: str = "", n: int = 50) -> dict:
    """Return unconsumed events for a mode and advance cursor."""
    s = _resolve_state_for_query(project)
    cursor = s.load_cursor(mode)
    events = s.read_events_since(mode, cursor)
    batch = events[:n]
    if batch:
        last_id = batch[-1].get("event_id", "")
        if last_id:
            s.save_cursor(mode, last_id)
    return {
        "mode": mode,
        "events": batch,
        "count": len(batch),
        "remaining": len(events) - len(batch),
    }
```

**Modify `GET /queue/{mode}`** to report unconsumed count using cursor.

---

## Phase 1: Auto-Routing (4 tasks, the core unlock)

### Task 1.1: Create `adversarial.py` -- Orange Team Wire-Speed Heuristics

**New file**: `~/.claude/sentinel/adversarial.py` (~150 lines)

This runs inside the daemon on every `post_tool` Edit/Write event. It pattern-matches against known vulnerability classes and queues injections.

**Architecture**: A list of rule dicts, each with:
- `name`: rule identifier
- `pattern`: regex to match (compiled at module load)
- `anti_pattern` (optional): regex that suppresses the finding if found within `scope_lines`
- `message`: human-readable finding text
- `severity`: critical / warning / info
- `category`: maps to OT strategy weight keys (security, edge_cases, scalability, error_handling)
- `confidence`: float, must be >= threshold (default 0.85)

**Rules to implement** (derived from Orange Team E1-E14):

Security rules:
- `network_binding`: `host="0.0.0.0"` -> bind to 127.0.0.1
- `debug_mode`: `debug=True` -> stack trace exposure
- `no_path_validation`: `open(data.get(` -> directory traversal

Correctness rules:
- `train_eval_mismatch`: `model.train()` without nearby `model.eval()` before inference -> dropout corruption (catches E1)
- `unbounded_append`: `.append(` with no size cap nearby -> memory growth (catches E10)
- `missing_cuda_guard`: `.forward()` or `.generate()` with no try/except -> OOM crash (catches E5)

Resource rules:
- `redundant_tokenization`: `tokenize(` inside a for loop -> tokenize once (catches E4)
- `scheduler_exhaustion`: fixed `num_training_steps` -> silent LR zero (catches E3)

**Main function signature**:
```python
def analyze_code_change(
    file_path: str,
    file_content: str,
    strategy_weights: dict[str, float],
    confidence_threshold: float = 0.85,
) -> AdversarialResult:
```

Returns `AdversarialResult` with a list of `Finding` objects, each containing `should_inject`, `injectable_text`, `confidence`, `severity`, `category`, `evidence`.

**Gating**: A finding only fires when:
1. `confidence >= confidence_threshold`
2. `strategy_weights[category] >= 0.15` (the relevant OT weight is high enough)
3. No anti-pattern found in scope (if anti_pattern defined)

---

### Task 1.2: Expand `heuristics.py` -- Prompt Forge + Idea Reactor + Token Economist

**Modify file**: `~/.claude/sentinel/heuristics.py` (currently 69 lines -> ~180 lines)

**Prompt Forge expansion** (maps to top 3 GRPO weights):

Rule 3 -- Implementation prompt missing anti-patterns:
- Trigger: prompt >100 chars, has action words (implement/add/create/build/write), no constraint words (don't/do not/avoid/never)
- Gate: `strategy_weights["anti_patterns"] >= 0.2`
- Inject: `[SENTINEL:PROMPT_FORGE] Add constraints: what should NOT change? Which files to leave alone?`

Rule 4 -- Question prompt with no anchoring:
- Trigger: prompt <80 chars, contains `?`, no file references
- Gate: `strategy_weights["specificity"] >= 0.2`
- Inject: `[SENTINEL:PROMPT_FORGE] Anchor your question: check {recent_files}`

**Idea Reactor** -- New function `analyze_stuck_pattern()`:
- Trigger: 3+ corrections in last 5 interactions
- Inject: `[SENTINEL:IDEA_REACTOR] 3+ corrections detected. Consider breaking the task smaller or trying a different approach.`

**Token Economist** -- New function `analyze_token_waste()`:
- Trigger: Same file read 3+ times in recent_tools
- Inject: `[SENTINEL:TOKEN_ECONOMIST] File read {N}x: {filename}. Consider caching or restructuring.`

---

### Task 1.3: Wire Auto-Analyzers into Daemon Hook Handlers

**Modify file**: `daemon.py`

**In `hook_post_tool()`**: After routing the event and updating context, run Orange Team + Token Economist analysis on Edit/Write events from non-mode terminals.

Logic:
1. Check `req.tool_name in ("Edit", "Write")` and `not is_mode_terminal(req.cwd)`
2. Read the modified file's content (try/except for missing files)
3. Call `adversarial.analyze_code_change(file_path, content, ot_weights)`
4. For each finding with `should_inject=True`, create an `Insight` and call `state.queue_injection(insight)`
5. Log `auto_injection_queued` event

Also run `analyze_token_waste(event, recent_tools)` for Read events.

**In `hook_user_prompt()`**: After the existing `analyze_prompt()` call, add:
1. Call `analyze_stuck_pattern()` with recent correction count
2. If it fires, append to the parts list (within noise budget)

**Critical: noise budget enforcement**:
- The total injections per turn must not exceed `MAX_CURATED_PER_TURN + MAX_AUTO_INJECT_PER_TURN` (currently 3 + 1 = 4)
- When candidates exceed budget, select by priority (Task 1.4)

---

### Task 1.4: Injection Priority via Meta-GRPO

**Modify**: `daemon.py:hook_user_prompt()` injection selection logic

Replace first-come-first-served with priority ranking:

1. Gather all candidate injections (curated from pending_injections + auto from heuristics)
2. For each candidate, compute: `priority = meta_weight[mode] * confidence * curated_bonus`
   - `curated_bonus = 1.2` for curated (mode terminals generated it), `1.0` for auto
3. Sort by priority descending
4. Select top N within noise budget
5. Track which injections were selected (for GRPO scoring)
6. Track which were suppressed (for interference detection)

This ensures that when Orange Team auto-injects a CRITICAL security finding while Prompt Forge auto-injects a mild specificity suggestion, the security finding wins.

---

### Task 1.5: Complexity-Aware Injection Confidence (Post-Restart)

**Problem**: The auto-inject rules use fixed confidence per rule, but the Quality Ladder analysis (see `docs/PROMPT_FORGE_ARTIFACTS.md` Section 6) reveals that optimal injection differs by prompt complexity. A Scope Guard injection is perfect for an MVP prompt ("rename X in Y.py") but irrelevant for a megaprompt that already has constraints. Conversely, a "add before/after code" suggestion is overkill for an MVP but exactly right for a mid-range implementation prompt.

GRPO can't learn this distinction because it optimizes one weight vector across all interactions. A correction after an over-injected MVP prompt penalizes the same weights that would reward that injection on a complex prompt.

**Fix in `heuristics.py:analyze_prompt()`**: Add prompt complexity classification and modulate confidence accordingly:

```python
# Classify prompt complexity
def _prompt_complexity(prompt: str) -> str:
    """Classify prompt as mvp, mid, or complex."""
    if len(prompt) < 100 and prompt.count("/") <= 1:
        return "mvp"
    if len(prompt) > 300 or "##" in prompt:
        return "complex"
    return "mid"
```

Then in each auto-inject rule, adjust confidence based on complexity:

| Rule | MVP confidence | Mid confidence | Complex confidence |
|------|---------------|----------------|-------------------|
| Scope Guard (Inject A) | 0.95 | 0.90 | 0.60 (likely already present) |
| Context Anchor (Inject C) | 0.85 | 0.80 | 0.55 (already specified code) |
| Verification (Inject B) | 0.70 | 0.85 | 0.90 |
| Anti-pattern reminder | 0.60 | 0.91 | 0.55 (already constrained) |

The Meta-GRPO priority system (`priority = meta_weight * confidence * curated_bonus`) then naturally routes the right injection to the right prompt type without needing a second weight vector. GRPO learns from adoption signal whether these confidence calibrations are correct.

**Estimated**: ~15 lines in `heuristics.py`. No test changes needed (existing tests don't depend on specific confidence values). Add after daemon restart and verify auto-routing is live.

---

## Integration Order

Execute in this order (each task builds on the previous):

```
Task 0.2 (scoring fix)     -- standalone, no deps, fix immediately         ✅ DONE
Task 0.3 (cursors)          -- standalone, no deps                          ✅ DONE
Task 0.1 (project routing)  -- verify after 0.3                             ✅ DONE
Task 1.1 (adversarial.py)   -- new file, no deps on 0.x                    ✅ DONE
Task 1.2 (heuristics expand) -- modifies existing, no deps on 1.1          ✅ DONE
Task 1.3 (daemon wiring)    -- depends on 1.1 + 1.2                        ✅ DONE
Task 1.4 (priority ranking) -- depends on 1.3                              ✅ DONE
--- DAEMON RESTART BOUNDARY ---
Task 1.5 (complexity-aware confidence) -- post-restart, after verifying auto-routing works
```

Tasks 0.2, 0.3, and 1.1 can run in parallel. Task 1.2 can run in parallel with 1.1.
Tasks 0.1-1.4 are COMPLETE (committed). Task 1.5 is post-restart follow-up.

---

## Testing Strategy

**Unit tests** (run after each task):
```bash
cd ~/.claude/sentinel && python3 -m pytest tests/ -v
```

**Integration test** (run after Task 1.3):
```bash
# 1. Start daemon
./start.sh daemon

# 2. Watch proofforge
./start.sh watch ~/projects/proofforge

# 3. Simulate a post_tool Edit event with a known-bad pattern
curl -s -X POST http://127.0.0.1:9100/hook/post_tool \
  -H "Content-Type: application/json" \
  -d '{"tool_name":"Edit","tool_input":{"file_path":"/tmp/test_bad.py"},"session_id":"test","cwd":"/Users/mghome/projects/proofforge"}'

# 4. Check that an injection was queued
cat ~/.claude/state/sentinel/projects/proofforge-079c4a/pending_injections.jsonl

# 5. Simulate a user_prompt and check additionalContext
curl -s -X POST http://127.0.0.1:9100/hook/user_prompt \
  -H "Content-Type: application/json" \
  -d '{"prompt":"fix the bug","session_id":"test","cwd":"/Users/mghome/projects/proofforge"}'
```

**End-to-end test** (run after Task 1.4):
- Open a proofforge Claude session
- Edit a file with a known vulnerability pattern (e.g., `host="0.0.0.0"`)
- On next prompt, verify `[SENTINEL:ORANGE_TEAM]` appears in the response context
- Confirm or correct to generate GRPO signal

---

## What This Unlocks

After Phase 0+1:
1. **Events route to per-project state** -> modes can analyze project-specific data
2. **Scoring is denoised** -> GRPO gets cleaner reward signal, weights can converge
3. **Mode cursors exist** -> modes consume incrementally, not 800-event backlogs
4. **6 auto-analyzers fire at wire speed** -> insights arrive without human intervention
5. **Meta-GRPO ranks injections** -> the best insights win when multiple modes compete
6. **The self-accelerating loop can begin** -> injection -> adoption -> GRPO reward -> better injection

This is the critical mass crossing. Below ~15% insight adoption rate, the system can't learn. Auto-routing gets insights in front of the user for the first time.

---

## Files Modified Summary

| File | Action | Lines Changed |
|------|--------|---------------|
| `scoring.py` | Modify | +20 (re-send detection, correction window) |
| `state.py` | Modify | +40 (cursor methods, events.jsonl touch) |
| `daemon.py` | Modify | +80 (consume endpoint, post_tool analysis, priority ranking) |
| `heuristics.py` | Modify | +110 (PF expansion, IR stuck detection, TE waste detection) |
| `adversarial.py` | **New** | ~150 (Orange Team wire-speed rules) |
| `tests/test_adversarial.py` | **New** | ~80 |
| `tests/test_scoring.py` | Modify | +20 (re-send and correction window tests) |
| **Total** | | ~500 new/modified lines |

---

## Parallel Proofforge Work

While Phase 0+1 is being implemented in the sentinel repo, the proofforge terminal can independently:

1. **Apply E1-E3 fixes** (critical Orange Team findings -- model.eval, /load endpoint, scheduler exhaustion)
2. **Run outstanding analysis items 1-3** (training_dynamics on all 9 checkpoints, manifold comparison, full 5-question analysis)
3. **Commit untracked training artifacts** (`git add data/ scripts/ python/ && git commit`)

These are independent and can happen concurrently.

---

## Phase 2 Preview (after Phase 0+1 is validated)

Phase 2 adds the oscillation mechanism (GRPO sigma scheduling) and cross-mode verification. It depends on Phase 1 being operational because:
- Oscillation requires adoption/dismissal signal (from auto-routing)
- Cross-verification requires modes to have consumed and generated findings
- The self-accelerating loop must be running before we can modulate it

Phase 2 design is documented in the Coach's cross-referential analysis mapping training dynamics patterns to Sentinel dynamics.
