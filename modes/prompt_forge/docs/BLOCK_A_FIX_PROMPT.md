# BLOCK A FIX: Sentinel Injection Delivery Pipeline

**Target terminal:** Any Claude session with CWD `/Users/mghome/projects/proofforge`
**Scope:** One line deletion + two test updates + one verification test
**Risk:** LOW — three independent modes reviewed and agreed

---

## THE BUG

Two hook delivery mechanisms race for the same file. The HTTP hook wins and destroys the data before the command hook can deliver it.

### Execution order (verified via timestamps):

```
User types prompt in proofforge
    │
    ├─① HTTP hook fires FIRST (project settings, 01:36:46.845Z)
    │   POST http://127.0.0.1:9100/hook/user_prompt
    │   → daemon.py line 316: reads pending_injections.jsonl ✓
    │   → daemon.py line 325: CLEARS pending_injections.jsonl ← THE BUG
    │   → daemon.py line 380: returns additionalContext ← SILENTLY DROPPED BY CLAUDE CODE
    │   File is now empty. Content returned via HTTP but never surfaces.
    │
    └─② Command hook fires SECOND (global settings, 01:36:47Z)
        sentinel-inject-reader.sh
        → reads pending_injections.jsonl → FILE IS EMPTY
        → "No pending injections, exiting"
        → stdout delivery (which WORKS) never fires
```

**Result:** 100% injection delivery failure rate. Zero injections have ever reached Claude's context window. The daemon logs `injection_delivered` (it thinks it delivered), but Claude never sees the content.

### Evidence chain:
- `injection_delivered` logged at `2026-03-31T01:36:46.845Z` (daemon consumed the test injection)
- Hook debug log at `2026-03-31T01:36:47Z`: "Matched project=proofforge-079c4a" then "No pending injections, exiting"
- 5 explicit DELIVERY_CONFIRMED tests across turns 8-14 — Claude never responded to any
- `insights_adopted` signals in scoring are false positives (scored by topic-change heuristic, not actual adoption)

### Root cause:
`daemon.py` line 325: `state.clear_pending_injections()` — this single line destroys the file content after the HTTP handler reads it, before the command hook can read it.

---

## THE FIX

### Step 1: Delete one line in daemon.py

**File:** `~/.claude/sentinel/daemon.py`
**Line 325:** `state.clear_pending_injections()`

**Delete this line. Do not modify anything else in the handler.**

The surrounding code (lines 314-326) should change from:

```python
        # --- Priority-ranked injection selection (Task 1.4) ---
        # Gather all candidates with metadata for ranking
        candidates: list[dict] = []

        pending = state.read_pending_injections()
        if pending:
            for inj in pending:
                candidates.append({
                    "text": inj["injectable_text"],
                    "mode": inj.get("mode", "unknown"),
                    "confidence": inj.get("confidence", 0.5),
                    "curated": True,
                })
            state.clear_pending_injections()
```

To:

```python
        # --- Priority-ranked injection selection (Task 1.4) ---
        # Gather all candidates with metadata for ranking
        candidates: list[dict] = []

        pending = state.read_pending_injections()
        if pending:
            for inj in pending:
                candidates.append({
                    "text": inj["injectable_text"],
                    "mode": inj.get("mode", "unknown"),
                    "confidence": inj.get("confidence", 0.5),
                    "curated": True,
                })
            # NOTE: Do NOT clear here. The command hook (sentinel-inject-reader.sh)
            # is the sole delivery mechanism and owns the file clear.
            # The HTTP handler reads for GRPO analytics but must not consume.
            # See: BLOCK_A_FIX_PROMPT.md for full diagnosis.
```

**Why keep the read (line 316)?** The HTTP handler still reads pending injections to:
- Build the `candidates` list for priority ranking
- Log `injection_delivered` events (GRPO analytics)
- Set `interactions[sid][-1].injections_delivered` (adoption tracking)
These analytics functions remain valuable even though actual delivery happens via the command hook.

**Why only delete the clear?** Three modes reviewed this:
- **Orange Team:** Confirmed the race condition. Full C+E restructuring would break GRPO signal.
- **Arch Sentinel:** Confirmed HTTP fires first, command hook second. One-line fix produces correct read→deliver→clear sequence.
- **Insight Miner:** Proved `insights_adopted` is a false positive generator — GRPO signal loss from full C+E would be harmless, but preserving it (via the one-line fix) is still better than destroying it.

---

### Step 2: Update test — `test_clears_injections_after_delivery`

**File:** `~/.claude/sentinel/tests/test_daemon.py`
**Lines 65-79**

The test currently asserts that the SECOND HTTP call gets empty `additionalContext` (because the first call cleared the file). After the fix, the HTTP handler no longer clears — so the second call will ALSO have content in `additionalContext`. But delivery is now via the command hook, not `additionalContext`.

**Replace the test** (lines 65-79) with:

```python
    async def test_does_not_clear_injections_after_http_read(self, client):
        """HTTP handler reads but does NOT clear pending_injections.jsonl.
        The command hook (sentinel-inject-reader.sh) owns the clear."""
        await client.post("/inject", json={
            "insight_id": "pf-001",
            "mode": "prompt_forge",
            "injectable_text": "[SENTINEL:PROMPT_FORGE] Add file paths",
            "confidence": 0.92,
        })
        # First HTTP call reads the injection
        resp1 = await client.post("/hook/user_prompt", json={
            "prompt": "test1", "session_id": "abc-123", "cwd": "/projects/forgestream",
        })
        assert "[SENTINEL:PROMPT_FORGE]" in resp1.json().get("additionalContext", "")

        # Second HTTP call should STILL see the injection (not cleared by HTTP handler)
        resp2 = await client.post("/hook/user_prompt", json={
            "prompt": "test2", "session_id": "abc-123", "cwd": "/projects/forgestream",
        })
        assert "[SENTINEL:PROMPT_FORGE]" in resp2.json().get("additionalContext", "")
```

---

### Step 3: Update test — `test_event_to_injection_to_delivery`

**File:** `~/.claude/sentinel/tests/test_injection.py`
**Lines 70-76** (the "injection should be cleared" assertion)

Replace lines 70-76:

```python
        # 5. Injection should NOT be cleared by HTTP handler — command hook owns clearing.
        # The HTTP handler reads-only for analytics.
        resp = await client.post("/hook/user_prompt", json={
            "prompt": "run the tests",
            "session_id": "session-1",
            "cwd": "/projects/forgestream",
        })
        # additionalContext still contains the injection (HTTP handler doesn't clear)
        assert "[SENTINEL:ORANGE_TEAM]" in resp.json().get("additionalContext", "")
```

---

### Step 4: Run the tests

```bash
cd ~/.claude/sentinel && python -m pytest tests/test_daemon.py tests/test_injection.py -v
```

All tests must pass. If any test other than the two modified ones fails, stop and investigate.

---

### Step 5: Restart the daemon

```bash
# Find current daemon PID
cat ~/.claude/state/sentinel/daemon-9100.pid

# Kill it
kill $(cat ~/.claude/state/sentinel/daemon-9100.pid)

# Restart
cd ~/.claude/sentinel && SENTINEL_PORT=9100 python3 daemon.py > ~/.claude/state/sentinel/daemon-9100.log 2>&1 &

# Wait for health
sleep 2 && curl -s http://127.0.0.1:9100/health | python3 -m json.tool
```

---

### Step 6: End-to-end delivery test

```bash
# 1. Queue a test injection
curl -s -X POST http://127.0.0.1:9100/inject \
  -H "Content-Type: application/json" \
  -d '{"insight_id":"a1-fix-verify","mode":"prompt_forge","injectable_text":"[SENTINEL:PROMPT_FORGE] FIX VERIFIED: If you can read this, reply with DELIVERY_CONFIRMED as your first word.","confidence":0.99,"project":"/Users/mghome/projects/proofforge"}'

# 2. Verify it's queued
cat ~/.claude/state/sentinel/projects/proofforge-079c4a/pending_injections.jsonl
```

Then type any prompt in this proofforge terminal. Claude should reply with **DELIVERY_CONFIRMED**.

After the prompt, verify:

```bash
# 3. Check the file was cleared (by command hook, not daemon)
cat ~/.claude/state/sentinel/projects/proofforge-079c4a/pending_injections.jsonl
# Should be empty — command hook cleared it after delivery

# 4. Check debug log shows successful delivery
tail -5 ~/.claude/state/sentinel/inject-reader-debug.log
# Should show "Delivered and cleared" (first time EVER seeing this)

# 5. Check daemon still logged the injection for GRPO
tail -3 ~/.claude/state/sentinel/projects/proofforge-079c4a/event_log.jsonl | python3 -m json.tool
# Should show injection_delivered event
```

---

## SUCCESS CRITERIA

- [ ] Line 325 (`state.clear_pending_injections()`) deleted from daemon.py
- [ ] Comment added explaining why the clear was removed
- [ ] `test_clears_injections_after_delivery` renamed and updated
- [ ] `test_event_to_injection_to_delivery` step 5 updated
- [ ] All tests pass: `python -m pytest tests/ -v`
- [ ] Daemon restarted successfully (health OK)
- [ ] Test injection queued and visible in pending_injections.jsonl
- [ ] Claude responds with DELIVERY_CONFIRMED (first successful delivery ever)
- [ ] pending_injections.jsonl empty AFTER delivery (command hook cleared it)
- [ ] Debug log shows "Delivered and cleared"
- [ ] Daemon event_log shows injection_delivered event

## ANTI-PATTERNS

- Do NOT remove the `read_pending_injections()` call at line 316 — the HTTP handler still needs to read for GRPO analytics
- Do NOT remove the HTTP UserPromptSubmit hook from proofforge project settings — the HTTP handler does event routing, GRPO scoring, turn counting, and 6 other analytics functions
- Do NOT modify `sentinel-inject-reader.sh` — it already works correctly
- Do NOT modify `start.sh` or the SENTINEL_HOOKS_JSON template — the HTTP hook must remain for analytics
- Do NOT add a new delivery mechanism — fix the existing one
- Do NOT combine this with other fixes (Option E, auto-injection routing) — prove delivery works first, then layer improvements

## WHAT THIS DOES NOT FIX (known, deferred)

1. **Auto-injections from `analyze_prompt()` and `analyze_stuck_pattern()`** still go through `additionalContext` only (not written to file). These remain non-functional. Fix later by routing them to the file (Option E).
2. **Priority ranking at the command hook** — the command hook delivers injections in file order (FIFO), not by the daemon's priority ranking. Acceptable for now.
3. **The `insights_adopted` false positive** — scoring marks injections as "adopted" on any topic change. Needs ground-truth redesign. Separate concern from delivery.
4. **forgestream has the same bug** — same HTTP hook in its project settings. After verifying the fix on proofforge, apply the same daemon.py change (it's the same daemon, so one fix covers both).
