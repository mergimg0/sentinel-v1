# Prompt Forge Artifacts

Generated: 2026-03-30T20:14Z (revised from initial draft)
Canonical source: /Users/mghome/Desktop/COMPLETE STATUS AUDIT - Strategy vs Reality.md
Project: proofforge-079c4a

## Ground Truth (verified 2026-03-30T20:14Z)

| Item | Verified State |
|------|---------------|
| Daemon | Running, port 9100, health OK |
| inject-reader.sh | EXISTS, 2624 bytes, executable, registered in settings.json |
| inject-reader timeout | timeout:10 IS SET (audit was wrong — it was already added) |
| inject-reader output format | PLAIN TEXT to stdout (NOT JSON with additionalContext key) |
| pending_injections.jsonl | EMPTY (0 bytes — was cleared by previous hook run) |
| UserPromptSubmit hooks | 2 entries: [5 global hooks], [1 sentinel inject reader] |
| Daemon Python files | All at ~/.claude/sentinel/*.py (NOT ~/.claude/sentinel/daemon/) |
| heuristics.py | EXISTS at ~/.claude/sentinel/heuristics.py with analyze_prompt() |
| extraction.py | DOES NOT EXIST |
| arch_sentinel.py | DOES NOT EXIST |
| Registry | 1 project: /Users/mghome/projects/proofforge |
| Queue depths | prompt_forge: 0 unconsumed, coach: 61, idea_reactor/arch_sentinel/token_economist: 107 each |
| Event routing | prompt_forge/orange_team/insight_miner get events; idea_reactor/arch_sentinel/token_economist get events but never consumed |
| claude --continue | EXISTS and works (continues most recent conversation in cwd) |
| GRPO global | iteration 26, specificity=0.267 highest, convergence_gap=0.991 |

## Quality Ladder

| Level | Name | Description | Key Signal |
|-------|------|-------------|------------|
| L0 | Bare Command | "fix it" — no target, no context | Zero specificity |
| L1 | Vague Intent | Names the area but nothing actionable | Has topic, lacks location |
| L2 | Targeted | Specific location + symptom/goal | File path or function named |
| L3 | Constrained | L2 + boundaries, patterns, file scope | "Don't break X", "use pattern Y" |
| L4 | Full Spec | L3 + success criteria, examples, anti-patterns | Definition of done included |

### SOS Weight Priority (global GRPO iteration 26)

1. **specificity** (0.267) — name exact files, functions, lines
2. **examples** (0.216) — show what success/failure looks like
3. **anti_patterns** (0.215) — call out what NOT to do
4. **context** (0.199) — surrounding state, why this matters now
5. constraints (0.065) — boundaries and limitations
6. success_criteria (0.022) — definition of done
7. simplify (0.016) — rewording for clarity

### Megaprompt Template

```
[SENTINEL:{MODE}] BLOCK {X} — {Title}

OBJECTIVE: {1-2 sentences, what and why}

CONTEXT: {Current verified state — not assumptions. Include file paths,
verified existence, measured values.}

STEP {X.1} — {Action name}:
1. {Specific command or action with full path}
2. {Expected output}
   -> YES: {next step}
   -> NO: {fallback}

STEP {X.2} — ...

SUCCESS CRITERIA:
- [ ] {Measurable, verifiable outcome}

ANTI-PATTERNS:
- Do NOT {specific bad action} — {why it's bad}

CONSTRAINTS:
- {Hard boundary}
```

## Auto-Inject Rules

| Condition | Action | Confidence Floor |
|-----------|--------|-----------------|
| Prompt is L0 (bare command) | Inject L2 rewrite suggestion | 0.90 |
| Prompt is L1 (vague intent) | Inject specific file/function additions | 0.85 |
| Prompt repeats previous correction | Inject context carry-forward | 0.88 |
| Same file read 3+ times | Inject extraction suggestion | 0.85 |
| 5+ edits without commit | Inject checkpoint reminder | 0.80 |
| Complex task with flat confidence | Suppress (multiply by 0.8) | N/A |

---

## Block Megaprompts

### Block A — Fix the Broken Delivery

```
[SENTINEL:PROMPT_FORGE] BLOCK A — Verify and Fix Hook Delivery Pipeline

OBJECTIVE: Confirm that sentinel-inject-reader.sh delivers injected text
to Claude's context window in a live proofforge session. This is the single
blocking dependency for all Sentinel autonomous operation.

CONTEXT:
- Hook: ~/.claude/hooks/sentinel-inject-reader.sh (2624 bytes, executable)
- Registration: UserPromptSubmit hook entry #2 of 2 in ~/.claude/settings.json
- Timeout: 10 seconds (already set)
- Output format: PLAIN TEXT to stdout via printf '%s\n' "$CONTEXT"
  The hook prints raw text, NOT JSON with an additionalContext key.
  ASSUMPTION: This matches how other working hooks output (skill-activation-prompt.mjs).
  This assumption is UNTESTED — if A1 fails, A2's FIRST action should be to verify
  the working hooks' output format. The skill-activation-prompt hook may actually
  output JSON with additionalContext, in which case the sentinel hook needs reformatting.
- pending_injections.jsonl: CURRENTLY EMPTY (0 bytes)
  Must queue a test injection before testing delivery.
- Debug log: ~/.claude/state/sentinel/inject-reader-debug.log
  Last entry shows: hook fires, matches proofforge project, but found
  "No pending injections, exiting" — the hook IS running correctly.
- Daemon: running, port 9100, health OK
- Registry: 1 project registered (/Users/mghome/projects/proofforge)

THE KEY QUESTION: The hook runs and outputs text. Does Claude Code surface
that stdout text in the model's context? The debug log proves execution.
The gap is: does the output reach Claude?

STEP A1 — Queue a test injection and test delivery:
1. Queue injection via daemon API:
   curl -s -X POST http://127.0.0.1:9100/inject \
     -H "Content-Type: application/json" \
     -d '{"insight_id":"a1-delivery-test","mode":"prompt_forge",
          "injectable_text":"[SENTINEL:PROMPT_FORGE] DELIVERY TEST: If you can read this sentence, reply with the exact word DELIVERY_CONFIRMED as your first word.","confidence":0.99,
          "project":"/Users/mghome/projects/proofforge"}'
2. Verify injection was queued:
   cat ~/.claude/state/sentinel/projects/proofforge-079c4a/pending_injections.jsonl
   -> Must show 1 line with the test text
3. Open a fresh Claude session in /Users/mghome/projects/proofforge:
   cd /Users/mghome/projects/proofforge && claude
4. Type any prompt (e.g., "What files changed recently?")
5. Check: does Claude's response contain DELIVERY_CONFIRMED or reference
   the SENTINEL:PROMPT_FORGE test text?
   -> YES: A1 passes. Proceed to A3.
   -> NO: Go to A2.
6. After the prompt, check debug log:
   tail -5 ~/.claude/state/sentinel/inject-reader-debug.log
   -> Should show "Delivered and cleared"
   Also verify:
   cat ~/.claude/state/sentinel/projects/proofforge-079c4a/pending_injections.jsonl
   -> Should be empty (hook cleared it after reading)

STEP A2 — Debug delivery failure (only if A1 fails):
1. Check debug log for the A1 attempt:
   tail -20 ~/.claude/state/sentinel/inject-reader-debug.log
   -> "Hook invoked" + "Matched project" + "CONTEXT length=N" + "Delivered and cleared"
   -> If all present: hook ran, output text, but Claude Code didn't surface it
2. Compare with a known-working hook:
   The skill-activation-prompt.mjs hook also outputs plain text to stdout
   and it DOES appear as system-reminder content. Check if it uses a different
   output format:
   echo '{"user_prompt":"test","cwd":"/tmp"}' | timeout 5 node ~/.claude/hooks/dist/skill-activation-prompt.mjs
3. The sentinel hook outputs via printf '%s\n' "$CONTEXT"
   The working hooks may output via different mechanisms. Compare:
   - Does skill-activation-prompt output JSON with an "additionalContext" key?
   - Or does it output raw text like the sentinel hook?
   This comparison reveals the required output format.
4. If the issue is output format: modify sentinel-inject-reader.sh to match
   the working hook's format exactly. Most likely fix:
   printf '{"additionalContext":"%s"}' "$(echo "$CONTEXT" | sed 's/"/\\"/g')"
5. If standalone test produces correct output but live still fails:
   Check Claude Code version (claude --version). The additionalContext
   surfacing behavior may have changed between versions.

STEP A3 — End-to-end pipeline verification:
1. Queue a SECOND test injection (different ID):
   curl -s -X POST http://127.0.0.1:9100/inject \
     -H "Content-Type: application/json" \
     -d '{"insight_id":"a3-e2e-test","mode":"coach",
          "injectable_text":"[SENTINEL:COACH] E2E PIPELINE TEST: Confirm receipt by saying PIPELINE_VERIFIED.","confidence":0.95,
          "project":"/Users/mghome/projects/proofforge"}'
2. In the proofforge session, type another prompt
3. Claude should see the COACH text and respond accordingly
4. Verify:
   - pending_injections.jsonl is empty (cleared after read)
   - Debug log shows "Delivered and cleared"
   - No errors in daemon log: tail -20 ~/.claude/state/sentinel/daemon-9100.log

SUCCESS CRITERIA:
- [ ] Test injection queued and visible in pending_injections.jsonl
- [ ] Hook fires on prompt (debug log confirms)
- [ ] Hook output reaches Claude's context (Claude references injected text)
- [ ] pending_injections.jsonl cleared after delivery
- [ ] End-to-end: inject API -> daemon queues -> hook reads -> Claude acts
- [ ] Debug log shows clean execution with no errors

ANTI-PATTERNS:
- Do NOT assume delivery works because the hook runs — execution != delivery
- Do NOT modify the hook script before testing as-is — baseline first
- Do NOT test in a sentinel mode terminal — test in a real proofforge session
  (sentinel mode cwds don't match registry, hook exits with "No project match")
- Do NOT clear pending_injections.jsonl manually — let the hook prove itself
- Do NOT skip the debug log check — it's the only ground truth for hook execution

CONSTRAINTS:
- Test in /Users/mghome/projects/proofforge only (only registered project)
- Do not modify other hooks during testing
- If A2 debugging exceeds 3 attempts, escalate — do not rewrite from scratch
```

### Block B — Make Mode Terminals Autonomous

```
[SENTINEL:PROMPT_FORGE] BLOCK B — Build Consumption Loops for Mode Terminals

PREREQUISITE: Block A must be verified (delivery pipeline working).
Do NOT begin this block until A3 success criteria are met.

OBJECTIVE: Implement Fix 5 from the Meta-Orchestration Strategy — add
auto-consumption loops so mode terminals wake up when new events arrive
instead of sitting idle at interactive prompts.

CONTEXT:
- 7 mode terminals: prompt_forge, orange_team, insight_miner, coach,
  idea_reactor, arch_sentinel, token_economist
- Current queue depths (verified 2026-03-30T20:14Z):
  prompt_forge: 0 unconsumed (was consumed this session)
  orange_team: 0 unconsumed
  insight_miner: 0 unconsumed
  coach: 61 unconsumed
  idea_reactor: 107 unconsumed (never consumed)
  arch_sentinel: 107 unconsumed (never consumed)
  token_economist: 107 unconsumed (never consumed)
- Launcher: ~/.claude/sentinel/start.sh, open_terminal() function
  Creates /tmp/sentinel-launch-*.sh scripts that run:
    claude --dangerously-skip-permissions -p "initial prompt"
    claude --dangerously-skip-permissions --resume
  There is NO loop after --resume. Modes idle at interactive prompt.
- claude --continue: VERIFIED flag, continues most recent conversation in cwd
- Queue depth API: GET /queue/{mode}?project=proofforge-079c4a
  Returns: {"mode":"...","project":"...","pending_events":N,"unconsumed":N}

STEP B1 — Add consumption loop to open_terminal() in start.sh:
1. Edit ~/.claude/sentinel/start.sh
2. Add a 5th parameter to open_terminal() for project_id:
   open_terminal() currently takes: title=$1, dir=$2, auto_prompt=$3, project_path=$4
   Add: project_id=$5
   Update all call sites in open_all_terminals() to pass PROJECT_ID as $5.
3. In the generated launcher heredoc, add project_id export BEFORE the
   claude commands:
   ```bash
   export SENTINEL_PROJECT_ID="$project_id"  # expanded at generation time
   ```
   Because the launcher uses an UNQUOTED heredoc (`<< LAUNCHER`, not
   `<< 'LAUNCHER'`), shell variables ARE expanded at generation time.
   This is correct — $project_id resolves when start.sh runs, not when
   the launcher runs. Verify this is the intended behavior.
4. After the `claude --resume` line (line ~178), append consumption loop:
   ```bash
   # --- Consumption loop (Fix 5) ---
   # Wait for interactive session to exit before starting loop.
   # The `claude --resume` above blocks until the user exits the session.
   # Only then does this loop start — so there is NO race condition with
   # an active interactive session.
   MODE_UNDERSCORE=$(basename "$(pwd)" | tr '-' '_')
   trap 'exit 0' TERM INT
   while true; do
     sleep "${SENTINEL_POLL_INTERVAL:-300}"
     # Check if another claude process is already running in this terminal
     if pgrep -f "claude.*--dangerously" > /dev/null 2>&1; then
       continue  # Skip this cycle — interactive session is active
     fi
     QUEUE_JSON=$(curl -s "http://127.0.0.1:${SENTINEL_PORT:-9100}/queue/${MODE_UNDERSCORE}?project=${SENTINEL_PROJECT_ID}" 2>/dev/null)
     if [ -z "$QUEUE_JSON" ] || echo "$QUEUE_JSON" | python3 -c "import sys,json; json.load(sys.stdin)" 2>/dev/null; [ $? -ne 0 ]; then
       continue  # Daemon unreachable or bad JSON — skip this cycle
     fi
     PENDING=$(echo "$QUEUE_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin).get('unconsumed',0))" 2>/dev/null || echo "0")
     if [ "$PENDING" -gt "${SENTINEL_MIN_EVENTS:-10}" ]; then
       claude --dangerously-skip-permissions --continue \
         -p "You have $PENDING unconsumed events. Consume and analyze them. Focus on high-signal user_prompt and post_tool events. STALENESS WARNING: Events older than 1 hour may be outdated — note the timestamps and flag stale insights as low-confidence. For findings with confidence >= 0.85, auto-inject via POST /inject."
     fi
   done
   ```
5. The `claude --resume` call BLOCKS until the interactive session exits.
   After exit, the consumption loop starts. If the user re-enters the
   terminal and starts a new interactive claude session, the `pgrep` guard
   prevents the loop from firing `claude --continue` concurrently.
   This eliminates the race condition (CRITICAL-2).
6. Only add the loop when AUTO_CONSUME is true:
   ```bash
   if [ "$auto" = "true" ]; then
     # append consumption loop to launcher
   fi
   ```
   When AUTO_CONSUME=false (default), behavior is unchanged (no regression).

STEP B2 — Add auto-inject rules to mode CLAUDE.md files:
1. For each mode in ~/.claude/sentinel/modes/*/CLAUDE.md:
   a. First check: grep -q "Auto-Inject Policy" CLAUDE.md
      If found: skip (idempotency guard — prevents double-append on re-run)
   b. If not found, append:
   ```
   ## Auto-Inject Policy

   When your analysis produces a finding:
   - Confidence >= 0.85: POST to /inject automatically. Tag: [SENTINEL:{MODE}] AUTO-INJECT.
   - Confidence < 0.85: Present finding, wait for user approval before injecting.
   - Rate limit: Maximum 3 auto-injections per consumption cycle.
   - For coach and token_economist: use 0.90 threshold (higher bar — these
     directly affect user workflow).
   - STALENESS: Do not auto-inject from events older than 1 hour. Flag stale
     findings as confidence *= 0.5 and present for manual review instead.
   - DEDUPLICATION: Before injecting, check if the daemon already queued a
     similar insight (same pattern + same file). The daemon runs its own
     heuristics (OT analysis, token waste) — mode terminals should summarize
     and contextualize, not re-detect the same patterns.
   ```
2. Update the mode-specific CLAUDE.md files, not the project CLAUDE.md.
3. Keep existing CLAUDE.md content intact — append only if guard passes.

STEP B3 — Test consumption loop:
NOTE: `./start.sh mode <name>` does NOT use open_terminal() — it execs
claude directly. The consumption loop is only in the launcher scripts
generated by open_terminal(), called from open_all_terminals() via
`./start.sh full`. Test with `full`, not `mode`.

1. Test with a single mode first by calling open_terminal() directly:
   ```bash
   # Manually test the generated launcher for coach
   AUTO_CONSUME=true SENTINEL_POLL_INTERVAL=60 ~/.claude/sentinel/start.sh full
   ```
   This opens ALL mode terminals. To test just one, temporarily comment
   out the other open_terminal() calls in open_all_terminals().
   Alternative: extract the generated launcher and run it manually:
   ```bash
   cat /tmp/sentinel-launch-sentinel--coach-*.sh  # inspect generated script
   bash /tmp/sentinel-launch-sentinel--coach-*.sh  # run it
   ```
2. Verify the generated launcher contains the consumption loop:
   grep "Consumption loop" /tmp/sentinel-launch-sentinel--coach-*.sh
3. In the coach terminal, complete the initial analysis, then exit claude
4. The consumption loop should start. Wait 60 seconds.
5. Check: coach unconsumed drops toward 0
6. If successful, relaunch all modes:
   AUTO_CONSUME=true ~/.claude/sentinel/start.sh full

SUCCESS CRITERIA:
- [ ] open_terminal() accepts 5th arg (project_id), exports SENTINEL_PROJECT_ID
- [ ] All open_terminal() call sites in open_all_terminals() pass PROJECT_ID
- [ ] Generated launcher contains consumption loop when AUTO_CONSUME=true
- [ ] Loop has SIGTERM trap and pgrep guard against concurrent claude processes
- [ ] MODE_UNDERSCORE correctly derived from directory name (hyphen -> underscore)
- [ ] Daemon curl failure gracefully skips cycle (doesn't crash loop)
- [ ] At least coach auto-consumes after poll interval fires
- [ ] Coach unconsumed drops from 61 to 0 after consumption cycle
- [ ] Auto-inject rules in all 7 mode CLAUDE.md files (with idempotency guard)
- [ ] CLAUDE.md has staleness + deduplication rules
- [ ] Rate limit: max 3 auto-injections per cycle per mode
- [ ] No regression: AUTO_CONSUME=false preserves current behavior
- [ ] Test via `./start.sh full` NOT `./start.sh mode` (mode skips open_terminal)

ANTI-PATTERNS:
- Do NOT use poll intervals <60s — wastes API calls and tokens
- Do NOT auto-inject below 0.85 confidence — noise kills trust
- Do NOT skip the rate limit — a runaway mode floods the working session
- Do NOT assume all modes need same threshold — coach/token_economist use 0.90+
- Do NOT build the loop in Python — bash matches existing launcher pattern
- Do NOT use `claude --resume` in the loop — use `claude --continue`
- Do NOT hardcode project ID — it must be expanded at launcher generation time
  (unquoted heredoc expands $project_id from open_terminal's scope)
- Do NOT fire `claude --continue` while an interactive session is running —
  use `pgrep -f "claude.*--dangerously"` to guard. The `--resume` blocks,
  but users may restart interactive sessions after the loop begins.
- Do NOT test with `./start.sh mode <name>` — that subcommand execs claude
  directly, bypassing open_terminal() entirely. Use `./start.sh full`.
- Do NOT auto-inject from events >1 hour old — stale events produce misleading
  analysis. Apply confidence *= 0.5 for stale and route to manual review.
- Do NOT re-detect patterns the daemon already detected — mode terminals should
  summarize and contextualize daemon findings, not duplicate heuristic analysis

CONSTRAINTS:
- Must use existing daemon API endpoints (no new daemon code for this block)
- Poll interval must be >= 60 seconds
- Consumption loop must exit cleanly on SIGTERM
- Loop only fires after interactive `claude --resume` session exits
- pgrep guard prevents concurrent claude processes in same terminal
- Daemon curl failure = skip cycle (don't crash, don't retry aggressively)
```

### Block C — Complete Phase 1

```
[SENTINEL:PROMPT_FORGE] BLOCK C — Complete Phase 1 Remaining Items

PREREQUISITE: Block A verified. Independent of Block B — can run in parallel.

OBJECTIVE: Implement 3 remaining Phase 1 items: complexity-aware injection
confidence (Task 1.5), Insight Miner extraction heuristics, and Arch
Sentinel daemon-side heuristics.

CONTEXT:
- All daemon code lives at ~/.claude/sentinel/*.py (NOT in a daemon/ subdir)
- heuristics.py EXISTS at ~/.claude/sentinel/heuristics.py
  Already has: analyze_prompt(), AutoInjectResult dataclass, action/constraint
  word detection, strategy weight checking. ~100+ lines.
  C1 EXTENDS this file — does not create a new one.
- scoring.py EXISTS with correction_severity(), re-send detection,
  response quality scoring
- extraction.py DOES NOT EXIST — C2 creates it
- arch_sentinel.py DOES NOT EXIST — C3 creates it (but NOT in daemon/ subdir)
- daemon.py has /inject endpoint (line 521) and post_tool handler (line 393)
- Tests at ~/.claude/sentinel/tests/ (test_heuristics.py, test_scoring.py, etc.)
- Import pattern: `import config`, `from models import Interaction`

STEP C1 — Task 1.5: Complexity-aware injection confidence:
Target: ~/.claude/sentinel/heuristics.py (EXTEND existing file)
GATING: Build the functions now but do NOT wire into the /inject endpoint
yet. The GRPO orbit is unstable (bimodal oscillation between 0.009 and
0.676, convergence_gap=0.991). Confidence modulation interacts with GRPO
scoring — applying it while the orbit is this noisy would add another
source of variance. Wire it in when convergence_gap < 0.5.

1. Add after the existing analyze_prompt() function:

   def classify_complexity(prompt: str, recent_files: list[str]) -> str:
       """Classify prompt complexity: mvp, mid, or complex."""
       token_count = len(prompt.split())
       file_count = len(set(recent_files))
       uncertainty = bool(re.search(
           r"\b(?:maybe|should I|which approach|not sure|thoughts on)\b",
           prompt, re.IGNORECASE
       ))
       if uncertainty or file_count >= 3 or token_count > 200:
           return "complex"
       if file_count >= 2 or token_count > 50:
           return "mid"
       return "mvp"

   _COMPLEXITY_MULTIPLIER = {"mvp": 1.1, "mid": 1.0, "complex": 0.8}

   def modulate_confidence(base: float, complexity: str) -> float:
       """Apply complexity-based confidence scaling."""
       return min(0.99, base * _COMPLEXITY_MULTIPLIER.get(complexity, 1.0))

2. DO NOT wire into daemon.py yet. Instead, add a gated activation point:
   In daemon.py's /inject endpoint (line 548), add a commented-out block:
   # --- C1 GATED: Activate when GRPO convergence_gap < 0.5 ---
   # from heuristics import classify_complexity, modulate_confidence
   # complexity = classify_complexity(req.injectable_text, [])
   # insight.confidence = modulate_confidence(insight.confidence, complexity)
   This makes it trivial to activate later without re-reading the codebase.

3. Add tests to ~/.claude/sentinel/tests/test_heuristics.py:
   - test_classify_mvp: short prompt, 0-1 files -> "mvp"
   - test_classify_complex: "should I refactor" + 3 files -> "complex"
   - test_modulate_caps_at_099: mvp with 0.95 -> 0.99 not 1.045
   - test_modulate_complex_suppresses: 0.90 * 0.8 = 0.72
   Tests validate the logic even though it's not wired in yet.

STEP C2 — Build extraction.py (Insight Miner heuristics):
Target: ~/.claude/sentinel/extraction.py (NEW file)
1. Implement 3 pattern detectors:

   from __future__ import annotations
   from collections import Counter
   from typing import Optional, NamedTuple

   class ExtractionResult(NamedTuple):
       pattern: str
       confidence: float
       injectable_text: str

   def detect_hot_path(events: list[dict]) -> Optional[ExtractionResult]:
       """Same file in Read/Edit 3+ times in last 20 events."""
       recent = events[-20:]
       files = [e["payload"]["file"] for e in recent
                if e.get("event_type") == "post_tool"
                and e.get("payload", {}).get("file")]
       counts = Counter(files)
       for path, n in counts.most_common(1):
           if n >= 3:
               return ExtractionResult(
                   "hot_path", 0.85,
                   f"[SENTINEL:INSIGHT_MINER] {path} read/edited {n} times "
                   f"in last 20 events — consider extracting needed section"
               )
       return None

   def detect_session_continuity(events: list[dict]) -> Optional[ExtractionResult]:
       """User correction followed by near-identical next prompt."""
       from scoring import correction_severity  # reuse existing regex-based detection

       prompts = [e for e in events if e.get("event_type") == "user_prompt"]
       if len(prompts) < 2:
           return None
       last = prompts[-1].get("payload", {}).get("prompt", "")
       prev = prompts[-2].get("payload", {}).get("prompt", "")
       # Use scoring.py's regex-based correction detection (word-boundary aware)
       # correction_severity returns 0.0 (none), 0.5 (mild), 1.0 (hard)
       if correction_severity(prev) < 0.5:
           return None
       # Check token overlap between correction and next prompt
       last_tokens = set(last.lower().split())
       prev_tokens = set(prev.lower().split())
       if not last_tokens:
           return None
       overlap = len(last_tokens & prev_tokens) / len(last_tokens)
       if overlap > 0.6:
           return ExtractionResult(
               "session_continuity", 0.80,
               "[SENTINEL:INSIGHT_MINER] Repeated correction pattern — "
               "working Claude may be missing context from earlier turns"
           )
       return None

   def detect_commit_checkpoint(events: list[dict]) -> Optional[ExtractionResult]:
       """5+ Edit/Write events to same file without intervening git commit.

       IMPORTANT: post_tool events store tool_output_summary (stdout), NOT the
       command text. A "git commit" bash command outputs "1 file changed..."
       not "git commit". So we check pre_tool events instead, which store
       tool_input containing the actual bash command.

       Event types used:
       - post_tool with tool_name Edit/Write: counts edits per file
       - pre_tool with tool_name Bash + "git commit" in tool_input.command:
         clears the edit counter (commit detected)
       """
       edits: Counter[str] = Counter()
       for e in events:
           event_type = e.get("event_type", "")
           payload = e.get("payload", {})

           if event_type == "post_tool":
               tool = payload.get("tool_name", "")
               if tool in ("Edit", "Write") and payload.get("file"):
                   edits[payload["file"]] += 1

           elif event_type == "pre_tool":
               tool = payload.get("tool_name", "")
               tool_input = payload.get("tool_input", {})
               command = tool_input.get("command", "") if isinstance(tool_input, dict) else ""
               if tool == "Bash" and "git commit" in command:
                   edits.clear()

       for path, n in edits.most_common(1):
           if n >= 5:
               return ExtractionResult(
                   "commit_checkpoint", 0.82,
                   f"[SENTINEL:INSIGHT_MINER] {path} has {n} uncommitted edits "
                   f"— suggest checkpoint commit"
               )
       return None

   def run_all(events: list[dict]) -> list[ExtractionResult]:
       """Run all extractors, return non-None results."""
       detectors = [detect_hot_path, detect_session_continuity, detect_commit_checkpoint]
       return [r for d in detectors if (r := d(events)) is not None]

2. Wire into daemon.py's post_tool handler (line 393):
   After recording the event, call:
   from extraction import run_all as run_extraction
   results = run_extraction(recent_events_for_project)
   for r in results:
       # Auto-queue if above threshold
       ...
3. Add tests: ~/.claude/sentinel/tests/test_extraction.py
   - test_hot_path_triggers_at_3
   - test_hot_path_no_trigger_at_2
   - test_session_continuity_detects_correction_repeat
   - test_commit_checkpoint_clears_on_commit
   - test_run_all_returns_multiple

STEP C3 — Build arch_sentinel heuristics:
Target: ~/.claude/sentinel/arch_sentinel_heuristics.py (NEW file)

DESIGN NOTE: The daemon already reads file content on Edit/Write events
(daemon.py line 417: `content = Path(file_path).read_text()`). The circular
import detector receives this already-loaded content as a parameter — it
does NOT do its own filesystem access. For checking the reverse direction
(does the imported module import us back?), we use a file content cache
built from recent Read/Edit/Write events in the session. The daemon's
state._recent_tools tracks the last 30 tool calls with file paths. The
daemon's post_tool handler already loads content for Orange Team analysis.
We extend this: pass a dict[str, str] mapping file_path -> content for
recently-touched files.

1. Implement 2 pattern detectors:

   from __future__ import annotations
   import re
   from typing import Optional, NamedTuple

   class ArchResult(NamedTuple):
       pattern: str
       confidence: float
       injectable_text: str

   _GENERATED_PATTERNS = re.compile(
       r"node_modules/|dist/|\.min\.|__pycache__/|\.pyc$|vendor/|build/"
   )

   _IMPORT_RE = re.compile(
       r"^\s*(?:import\s+[\w.]+|from\s+\.{0,3}([\w.]+)\s+import)", re.MULTILINE
   )
   # NOTE: \.{0,3} handles relative imports: from .utils import foo,
   # from ..models import bar, from ...core import baz

   def detect_large_module(file_path: str, line_count: int) -> Optional[ArchResult]:
       """Flag files >500 lines, skip generated/vendored paths."""
       if _GENERATED_PATTERNS.search(file_path):
           return None
       if line_count > 500:
           return ArchResult(
               "large_module", 0.65,
               f"[SENTINEL:ARCH_SENTINEL] {file_path} is {line_count} lines "
               f"— consider splitting into submodules"
           )
       return None

   def detect_circular_import(
       edited_file: str,
       edited_content: str,
       recent_file_cache: dict[str, str],
   ) -> Optional[ArchResult]:
       """Bidirectional import check using event-cache, no filesystem access.

       recent_file_cache: {file_path: content} built from recent Read/Edit/Write
       events in the session. The daemon populates this from content it already
       loads for Orange Team analysis (daemon.py:417).

       Only checks files already in the cache — if the imported module hasn't
       been touched this session, we can't check it (acceptable: we only care
       about files the user is actively working on).
       """
       from pathlib import Path

       imports_in_edited = set()
       for m in _IMPORT_RE.finditer(edited_content):
           mod = m.group(1) or m.group(0).split()[-1]
           imports_in_edited.add(mod.split(".")[0])

       edited_module = Path(edited_file).stem
       edited_dir = str(Path(edited_file).parent)

       for imported_mod in imports_in_edited:
           # Check cached files for reverse import
           for cached_path, cached_content in recent_file_cache.items():
               cached_stem = Path(cached_path).stem
               if cached_stem != imported_mod:
                   continue
               # This cached file matches the imported module name
               if re.search(
                   rf"\bimport\b.*\b{re.escape(edited_module)}\b",
                   cached_content
               ):
                   return ArchResult(
                       "circular_import", 0.70,
                       f"[SENTINEL:ARCH_SENTINEL] Potential circular import: "
                       f"{edited_file} <-> {cached_path}"
                   )
       return None

2. Wire into daemon.py's post_tool handler.
   PLACEMENT: After the Token Economist block (after line ~462), still
   inside the `if not from_mode:` block. Do NOT place inside the Orange
   Team's `if req.tool_name in ("Edit", "Write")` branch — the arch
   sentinel must be a sibling block, not nested inside OT's conditional.

   Structure:
   ```python
   if not from_mode:
       # Orange Team (existing, lines 414-441)
       if req.tool_name in ("Edit", "Write") and file_path:
           ...  # existing OT code

       # Token Economist (existing, lines 443-462)
       if req.tool_name == "Read":
           ...  # existing TE code

       # === NEW: Arch Sentinel + file content cache ===
       if req.tool_name in ("Edit", "Write") and file_path:
           try:
               content_for_cache = Path(file_path).read_text()
           except Exception:
               content_for_cache = ""
           if content_for_cache:
               state.update_file_cache(file_path, content_for_cache)
               # Check heuristics
               from arch_sentinel_heuristics import detect_large_module, detect_circular_import
               line_count = content_for_cache.count('\n') + 1
               large = detect_large_module(file_path, line_count)
               if large:
                   state.queue_injection(Insight(...))
               circ = detect_circular_import(
                   file_path, content_for_cache, state.file_content_cache
               )
               if circ:
                   state.queue_injection(Insight(...))
   ```

   NOTE: This re-reads the file (OT already read it above). To avoid
   double-read, hoist the `content = Path(file_path).read_text()` to the
   start of the Edit/Write branch and share it:
   ```python
   if req.tool_name in ("Edit", "Write") and file_path:
       try:
           content = Path(file_path).read_text()
       except Exception:
           content = ""
       # OT analysis uses `content`
       if content:
           ot_weights = state.load_sos("orange_team").weights
           ot_result = analyze_code_change(file_path, content, ot_weights)
           ...
       # Arch sentinel uses same `content`
       if content:
           state.update_file_cache(file_path, content)
           ...
   ```
   This is a minor refactor of the existing OT block to share the read.

   In state.py, add file content cache with proper eviction:
   ```python
   def __init__(self, ...):
       ...
       self._file_content_cache: dict[str, str] = {}
       self._file_cache_order: list[str] = []  # LRU tracking

   @property
   def file_content_cache(self) -> dict[str, str]:
       return dict(self._file_content_cache)  # defensive copy

   def update_file_cache(self, path: str, content: str) -> None:
       """Update cache with LRU eviction. Promotes on re-update."""
       if path in self._file_content_cache:
           self._file_cache_order.remove(path)  # remove old position
       self._file_content_cache[path] = content
       self._file_cache_order.append(path)  # add to end (most recent)
       # Evict oldest
       while len(self._file_cache_order) > 20:
           evict = self._file_cache_order.pop(0)
           self._file_content_cache.pop(evict, None)
   ```
   This fixes the eviction bug: actively-edited files are promoted to the
   end of the LRU list, so they won't be evicted while stale files will.

3. Add tests: ~/.claude/sentinel/tests/test_arch_sentinel.py
   - test_large_module_triggers_at_501
   - test_large_module_skips_node_modules
   - test_large_module_skips_pycache
   - test_circular_import_detected_from_cache: pass cache with reverse import
   - test_circular_import_no_match_when_not_in_cache: imported module not in
     cache -> returns None (correct: we don't do filesystem access)
   - test_circular_import_detects_relative_import: "from .utils import foo"
   - test_no_false_positive_on_unrelated_import
   Also add to ~/.claude/sentinel/tests/test_state.py:
   - test_file_cache_update_promotes_lru: update same file twice, verify
     it moves to end of eviction order
   - test_file_cache_evicts_at_21: add 21 files, verify first is evicted
   - test_file_cache_defensive_copy: modifying returned dict doesn't affect internal state

SUCCESS CRITERIA:
- [ ] classify_complexity returns mvp/mid/complex correctly
- [ ] classify_complexity and modulate_confidence have passing tests
- [ ] C1 is NOT wired into /inject (gated comment block present, not active)
- [ ] extraction.py detects hot_path, session_continuity, commit_checkpoint
- [ ] session_continuity uses scoring.correction_severity() (not substring match)
- [ ] commit_checkpoint checks pre_tool events for bash command (not tool_output_summary)
- [ ] arch_sentinel_heuristics.py detects circular imports (incl. relative) and large modules
- [ ] Circular import uses LRU file_content_cache (dict[str,str]), NOT filesystem reads
- [ ] state.py has update_file_cache() with LRU promotion on re-update
- [ ] file_content_cache evicts oldest (by access, not insertion) at >20 entries
- [ ] All new code has tests (>= 2 test cases per detector + cache behavior tests)
- [ ] Existing tests still pass: cd ~/.claude/sentinel && python -m pytest tests/
- [ ] C2 and C3 wired into daemon post_tool handler as sibling blocks (not nested)
- [ ] OT content read hoisted to share with arch_sentinel (no double file read)
- [ ] Integration smoke test: POST a mock post_tool event, verify injection queued
- [ ] All files at ~/.claude/sentinel/*.py (correct path)

ANTI-PATTERNS:
- Do NOT create files in ~/.claude/sentinel/daemon/ — that directory doesn't exist
  All daemon code is at ~/.claude/sentinel/*.py
- Do NOT wire C1 into the /inject endpoint now — GRPO orbit is unstable
  (bimodal oscillation, convergence_gap=0.991). Gate it for convergence_gap < 0.5.
- Do NOT add filesystem reads to arch_sentinel — the daemon already reads file
  content for Orange Team; reuse that. The _file_content_cache is populated from
  content the daemon already loads at daemon.py:417.
- Do NOT make thresholds configurable yet — hardcode, tune with GRPO later
- Do NOT use AST parsing for imports — regex is sufficient for v1
- Do NOT flag generated/vendored files (node_modules, dist, __pycache__)
- Do NOT over-engineer — 3 extraction patterns, 2 arch patterns, expand later
- Do NOT duplicate scoring.py logic — import correction_severity() if needed
- Do NOT modify the existing analyze_prompt() in heuristics.py — add new functions

CONSTRAINTS:
- All new files at ~/.claude/sentinel/ (flat, alongside daemon.py)
- Must not increase daemon startup by >100ms
- Stdlib + existing imports only (no new dependencies)
- Each heuristic must execute in <50ms per event
- Circular import detection is limited to files in the session cache — this is
  by design (we only care about files the user is actively working on)
```

---

## Revision Log

### v2 (2026-03-30T20:14Z) — Ground truth corrections

| Item | v1 (wrong) | v2 (verified) |
|------|-----------|---------------|
| Hook count | "hook #6 of 6" | 2 UserPromptSubmit entries, inject reader is entry #2 |
| Hook timeout | "has no timeout" | timeout:10 IS set |
| Hook output | "JSON with additionalContext" | Plain text to stdout |
| Pending injections | "1 pending coach injection" | 0 bytes (empty — already consumed) |
| File paths | ~/.claude/sentinel/daemon/*.py | ~/.claude/sentinel/*.py (flat) |
| heuristics.py | "create if absent" | EXISTS with analyze_prompt() |
| Coach unconsumed | 49 | 61 (grew since audit) |
| A1 test plan | "verify pending injection exists" | Must QUEUE injection first — file is empty |
| A2 expected output | "valid JSON with additionalContext" | Plain text matching skill-activation format |

### v3 (2026-03-30T20:20Z) — C1 gating + C3 event-cache fix

| Item | v2 (wrong/incomplete) | v3 (fixed) |
|------|----------------------|------------|
| C1 wiring | "Wire into /inject immediately" | GATED — build functions, don't wire until convergence_gap < 0.5. GRPO orbit is bimodal (0.009 vs 0.676), adding confidence modulation now adds noise. |
| C3 circular import | Used `read_file_fn` requiring filesystem access | Uses `recent_file_cache: dict[str, str]` populated from content daemon already loads at line 417 for OT analysis. No new filesystem reads. |
| C3 cache population | Not specified | state.py gets `_file_content_cache` dict, populated from Edit/Write events in post_tool handler. Capped at 20 entries. |
| C3 cache miss behavior | Would fail silently or error | Explicitly returns None — by design, only checks files touched this session. |
| Success criteria | "C1 wired into daemon" | "C1 NOT wired (gated comment block present)" |

### v4 (2026-03-30T20:30Z) — Orange Team adversarial review fixes (6 CRITICAL, 7 WARNING)

| ID | Issue | Fix Applied |
|----|-------|-------------|
| CRITICAL-1 | PROJECT_ID not in open_terminal() scope | Added 5th param (project_id), expanded at generation time via unquoted heredoc, exported as SENTINEL_PROJECT_ID |
| CRITICAL-2 | claude --continue race with interactive session | Loop runs AFTER --resume exits (blocking); pgrep guard prevents concurrent claude processes |
| CRITICAL-3 | B3 test uses `./start.sh mode` which skips open_terminal() | Fixed: test with `./start.sh full` or inspect generated launcher scripts |
| CRITICAL-4 | commit_checkpoint checks tool_output_summary (stdout) not command text | Fixed: check pre_tool events which store tool_input.command |
| CRITICAL-5 | "Wire after line 441" nests inside OT branch | Fixed: arch_sentinel is sibling block after Token Economist, inside `if not from_mode:` |
| CRITICAL-6 | Cache eviction by insertion order, not access order | Fixed: LRU list with promotion on re-update via update_file_cache() |
| WARNING-1 | Hook output format claimed "same as skill-activation" without verification | Added caveat: UNTESTED assumption, A2 must verify first |
| WARNING-3 | Double claude process if user restarts interactive session | pgrep guard added to loop |
| WARNING-4 | detect_session_continuity uses substring "no" match | Fixed: uses scoring.correction_severity() with proper regex word boundaries |
| WARNING-6 | B2 CLAUDE.md append not idempotent | Added grep guard: skip if "Auto-Inject Policy" already present |
| NOTE-1 | Mode terminals duplicate daemon heuristic analysis | Added deduplication rule to CLAUDE.md auto-inject policy |
| NOTE-2 | Circular import regex misses relative imports | Fixed: \.{0,3} prefix handles from .utils, from ..models |
| NOTE-3 | 107 stale events in 3 modes | Added staleness warning to consumption prompt + CLAUDE.md policy |
| NOTE-5 | No integration test for daemon wiring | Added integration smoke test to success criteria |
