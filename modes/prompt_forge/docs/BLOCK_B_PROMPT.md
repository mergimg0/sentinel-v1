# BLOCK B: Make Mode Terminals Autonomous (Fix 5)

**Prerequisite:** Block A delivery VERIFIED (A1 passes ✓)
**Scope:** Modify `~/.claude/sentinel/start.sh` + append to 7 mode CLAUDE.md files
**Parallel:** Can run simultaneously with Block C (no file overlap)
**Risk:** LOW-MEDIUM — modifies launcher infrastructure

---

## OBJECTIVE

Build auto-consumption loops so the 7 mode terminals wake up when new events arrive instead of sitting idle at interactive prompts. This is Fix 5 from the Meta-Orchestration Strategy — the one fix that was promised and never built.

## CURRENT STATE (verified 2026-03-31T02:55Z)

Queue depths (all have events, most never consumed):
- prompt_forge: 36 unconsumed
- orange_team: 36 unconsumed
- insight_miner: 36 unconsumed
- coach: 97 unconsumed
- idea_reactor: 143 unconsumed (NEVER consumed)
- arch_sentinel: 143 unconsumed (NEVER consumed)
- token_economist: 143 unconsumed (NEVER consumed)

Daemon: Running (PID 19816, port 9100, 2 projects registered)

## KEY FILES

- `~/.claude/sentinel/start.sh` — main launcher (the `open_terminal()` function at line 150)
- `~/.claude/sentinel/modes/*/CLAUDE.md` — mode-specific instructions (7 files)

## STEP B1 — Add consumption loop to open_terminal() in start.sh

**File:** `~/.claude/sentinel/start.sh`

### 1a. Add 5th parameter to open_terminal()

Change line 150-154 from:
```bash
open_terminal() {
    local title="$1"
    local dir="$2"
    local auto_prompt="${3:-}"
    local project_path="${4:-}"
```

To:
```bash
open_terminal() {
    local title="$1"
    local dir="$2"
    local auto_prompt="${3:-}"
    local project_path="${4:-}"
    local project_id="${5:-}"
```

### 1b. Export SENTINEL_PROJECT_ID in the launcher heredoc

In the heredoc block (lines 160-168), add the project_id export. Change from:
```bash
    cat > "$launcher" << LAUNCHER
#!/bin/bash
cd "$dir"
export SENTINEL_PROJECT="$project_path"
export SENTINEL_PORT="$SENTINEL_PORT"
clear
echo "=== $title ==="
echo ""
LAUNCHER
```

To:
```bash
    cat > "$launcher" << LAUNCHER
#!/bin/bash
cd "$dir"
export SENTINEL_PROJECT="$project_path"
export SENTINEL_PROJECT_ID="$project_id"
export SENTINEL_PORT="$SENTINEL_PORT"
clear
echo "=== $title ==="
echo ""
LAUNCHER
```

Note: The heredoc is UNQUOTED (`<< LAUNCHER`, not `<< 'LAUNCHER'`), so `$project_id` is expanded at generation time when `start.sh` runs. This is correct — the launcher script gets the literal value baked in.

### 1c. Add consumption loop after the --resume line

The auto_prompt branch (lines 170-179) currently ends after `claude --dangerously-skip-permissions --resume`. Add the consumption loop ONLY when `AUTO_CONSUME=true`.

Change lines 170-179 from:
```bash
    if [ -n "$auto_prompt" ]; then
        cat >> "$launcher" << LAUNCHER
echo "Auto-consuming events..."
echo ""
claude --dangerously-skip-permissions -p "$auto_prompt" 2>/dev/null
echo ""
echo "--- Initial analysis complete. Starting interactive session ---"
echo ""
claude --dangerously-skip-permissions --resume
LAUNCHER
```

To:
```bash
    if [ -n "$auto_prompt" ]; then
        cat >> "$launcher" << LAUNCHER
echo "Auto-consuming events..."
echo ""
claude --dangerously-skip-permissions -p "$auto_prompt" 2>/dev/null
echo ""
echo "--- Initial analysis complete. Starting interactive session ---"
echo ""
claude --dangerously-skip-permissions --resume
LAUNCHER
        # --- Consumption loop (Fix 5) ---
        if [ "${AUTO_CONSUME:-false}" = "true" ]; then
            cat >> "$launcher" << 'CONSUMELOOP'

# --- Auto-consumption loop (Fix 5 from Meta-Orchestration Strategy) ---
# The `claude --resume` above BLOCKS until the interactive session exits.
# This loop only starts AFTER the user exits the interactive session.
MODE_UNDERSCORE=$(basename "$(pwd)" | tr '-' '_')
trap 'exit 0' TERM INT
echo ""
echo "--- Interactive session ended. Starting consumption loop (${SENTINEL_POLL_INTERVAL:-300}s interval) ---"
echo ""
while true; do
  sleep "${SENTINEL_POLL_INTERVAL:-300}"
  # Guard: skip if another claude process is already running in this terminal
  if pgrep -f "claude.*--dangerously" > /dev/null 2>&1; then
    continue
  fi
  # Query daemon for unconsumed event count
  QUEUE_JSON=$(curl -s "http://127.0.0.1:${SENTINEL_PORT:-9100}/queue/${MODE_UNDERSCORE}?project=${SENTINEL_PROJECT_ID}" 2>/dev/null)
  # Skip if daemon unreachable or bad JSON
  if [ -z "$QUEUE_JSON" ]; then
    continue
  fi
  VALID=$(echo "$QUEUE_JSON" | python3 -c "import sys,json; json.load(sys.stdin); print('ok')" 2>/dev/null)
  if [ "$VALID" != "ok" ]; then
    continue
  fi
  PENDING=$(echo "$QUEUE_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin).get('unconsumed',0))" 2>/dev/null || echo "0")
  if [ "$PENDING" -gt "${SENTINEL_MIN_EVENTS:-10}" ]; then
    echo "[$(date)] Consuming $PENDING events..."
    claude --dangerously-skip-permissions --continue \
      -p "You have $PENDING unconsumed events. Consume and analyze them. Focus on high-signal user_prompt and post_tool events. STALENESS WARNING: Events older than 1 hour may be outdated — note the timestamps and flag stale insights as low-confidence. For findings with confidence >= 0.85, auto-inject via POST /inject."
  fi
done
CONSUMELOOP
        fi
```

**CRITICAL:** The consumption loop heredoc uses `<< 'CONSUMELOOP'` (QUOTED) — this prevents variable expansion at generation time. The variables `${SENTINEL_POLL_INTERVAL}`, `${SENTINEL_PORT}`, `${SENTINEL_PROJECT_ID}`, and `${SENTINEL_MIN_EVENTS}` are evaluated at RUNTIME in the launcher script, where they're set as environment variables from step 1b.

### 1d. Update all open_terminal() call sites in open_all_terminals()

In `open_all_terminals()` (lines 234+), every `open_terminal` call needs `"$PROJECT_ID"` as the 5th argument. There are 7 calls (coach, orange-team, prompt-forge, insight-miner, idea-reactor, arch-sentinel, token-economist) in the `if [ "$auto" = "true" ]` branch, and 7 in the `else` branch.

Example — change from:
```bash
        open_terminal "SENTINEL: Coach [$PROJECT_ID]" "$SENTINEL_HOME/modes/coach" \
            "Read your .claude/project_context.md ..." \
            "$PROJECT_PATH"
```

To:
```bash
        open_terminal "SENTINEL: Coach [$PROJECT_ID]" "$SENTINEL_HOME/modes/coach" \
            "Read your .claude/project_context.md ..." \
            "$PROJECT_PATH" \
            "$PROJECT_ID"
```

Do this for ALL 14 open_terminal() calls (7 in the auto branch, 7 in the else branch).

---

## STEP B2 — Add auto-inject rules to mode CLAUDE.md files

For each of the 7 mode directories in `~/.claude/sentinel/modes/`:
- coach
- orange-team
- prompt-forge
- insight-miner
- idea-reactor
- arch-sentinel
- token-economist

**Idempotency guard:** Before appending, check: `grep -q "Auto-Inject Policy" CLAUDE.md`. If already present, skip that file.

Append to each CLAUDE.md:

```markdown

## Auto-Inject Policy

When your analysis produces a finding:
- Confidence >= 0.85: POST to /inject automatically. Tag: [SENTINEL:{MODE}] AUTO-INJECT.
- Confidence < 0.85: Present finding, wait for user approval before injecting.
- Rate limit: Maximum 3 auto-injections per consumption cycle.
- For coach and token_economist: use 0.90 threshold (higher bar — these directly affect user workflow).
- STALENESS: Do not auto-inject from events older than 1 hour. Flag stale findings as confidence *= 0.5 and present for manual review instead.
- DEDUPLICATION: Before injecting, check if the daemon already queued a similar insight (same pattern + same file). The daemon runs its own heuristics (OT analysis, token waste) — mode terminals should summarize and contextualize, not re-detect the same patterns.
```

Replace `{MODE}` with the actual mode name in UPPER_SNAKE_CASE (e.g., `COACH`, `ORANGE_TEAM`, `PROMPT_FORGE`, `INSIGHT_MINER`, `IDEA_REACTOR`, `ARCH_SENTINEL`, `TOKEN_ECONOMIST`).

---

## STEP B3 — Verify the fix

### 3a. Inspect a generated launcher
```bash
# Generate launchers without opening terminals (dry run approach):
# Or just inspect after a full launch:
AUTO_CONSUME=true SENTINEL_POLL_INTERVAL=60 ~/.claude/sentinel/start.sh full
```

Then inspect:
```bash
cat /tmp/sentinel-launch-sentinel--coach-*.sh
# Should contain: "Auto-consumption loop (Fix 5)"
# Should contain: SENTINEL_PROJECT_ID
# Should contain: while true; do
```

### 3b. Verify CLAUDE.md updates
```bash
for dir in ~/.claude/sentinel/modes/*/; do
  name=$(basename "$dir")
  echo -n "$name: "
  grep -c "Auto-Inject Policy" "$dir/CLAUDE.md" 2>/dev/null || echo "MISSING"
done
```

All 7 should show `1`.

### 3c. Watch a consumption cycle
In one of the mode terminals (e.g., coach), complete the initial analysis, then exit the interactive claude session. The consumption loop should print:
```
--- Interactive session ended. Starting consumption loop (60s interval) ---
```
Wait 60 seconds. If coach has >10 unconsumed events, it should fire.

---

## SUCCESS CRITERIA

- [ ] `open_terminal()` accepts 5th arg (`project_id`), exports `SENTINEL_PROJECT_ID`
- [ ] All 14 `open_terminal()` call sites pass `"$PROJECT_ID"` as 5th arg
- [ ] Consumption loop heredoc uses QUOTED delimiter (`<< 'CONSUMELOOP'`) for runtime expansion
- [ ] Generated launcher contains consumption loop when `AUTO_CONSUME=true`
- [ ] Loop has `trap 'exit 0' TERM INT` for clean shutdown
- [ ] Loop has `pgrep` guard against concurrent claude processes
- [ ] `MODE_UNDERSCORE` correctly derived from directory name (hyphen -> underscore)
- [ ] Daemon curl failure gracefully skips cycle (doesn't crash loop)
- [ ] JSON validation skips cycle on bad response
- [ ] Auto-inject rules in all 7 mode CLAUDE.md files (with idempotency guard)
- [ ] CLAUDE.md has staleness + deduplication rules
- [ ] No regression: `AUTO_CONSUME=false` (default) preserves current behavior — no loop appended
- [ ] Test via `./start.sh full` NOT `./start.sh mode` (mode skips open_terminal)

## ANTI-PATTERNS

- Do NOT use poll intervals <60s — wastes API calls and tokens
- Do NOT auto-inject below 0.85 confidence — noise kills trust
- Do NOT skip the rate limit — a runaway mode floods the working session
- Do NOT assume all modes need same threshold — coach/token_economist use 0.90+
- Do NOT use `claude --resume` in the loop — use `claude --continue`
- Do NOT hardcode project ID in the consumption loop — it comes from `$SENTINEL_PROJECT_ID` set in the launcher preamble
- Do NOT fire `claude --continue` while an interactive session is running — the `pgrep` guard handles this
- Do NOT test with `./start.sh mode <name>` — that subcommand execs claude directly, bypassing `open_terminal()` entirely
- Do NOT use an unquoted heredoc for the consumption loop — variables like `${SENTINEL_POLL_INTERVAL}` must expand at RUNTIME, not at generation time

## CONSTRAINTS

- Must use existing daemon API endpoints (no new daemon code for this block)
- Poll interval must be >= 60 seconds
- Consumption loop must exit cleanly on SIGTERM
- Loop only fires after interactive `claude --resume` session exits (--resume blocks)
- pgrep guard prevents concurrent claude processes in same terminal
- Daemon curl failure = skip cycle (don't crash, don't retry aggressively)
