#!/bin/bash
# sentinel-learn-mode.sh — Automated teaching mode display loop
#
# Runs in a tmux pane. Watches for daemon-written trigger files,
# then spawns `claude --resume` workers for persistent-context analysis.
#
# Usage: sentinel-learn-mode.sh <mode> <mode_dir> <project_id> <project_state>
#   mode:          arch_sentinel | idea_reactor | orange_team
#   mode_dir:      path to mode's terminal directory (has CLAUDE.md, .claude/)
#   project_id:    sentinel project ID (e.g. lmr-interview-5d395f)
#   project_state: path to project state directory

set -uo pipefail

# shellcheck source=env.sh
source "$(dirname "$0")/env.sh"

MODE="$1"
MODE_DIR="$2"
PROJECT_ID="$3"
PROJECT_STATE="$4"
PORT="$SENTINEL_PORT"
TOKEN_FILE="$STATE_DIR/daemon-token"
TRIGGER_FILE="$PROJECT_STATE/modes/$MODE/trigger"

# [M2] Read fallback poll interval from config.json if available, else default 30s
FALLBACK_POLL_SECONDS=30
LEARN_CONFIG="$PROJECT_STATE/learning/config.json"
if [ -f "$LEARN_CONFIG" ]; then
    _cfg_poll=$(python3 -c "import json; print(json.load(open('$LEARN_CONFIG')).get('mode_fallback_poll_seconds', 30))" 2>/dev/null)
    if [ -n "$_cfg_poll" ] && [ "$_cfg_poll" -gt 0 ] 2>/dev/null; then
        FALLBACK_POLL_SECONDS="$_cfg_poll"
    fi
fi

# [I2] Cross-platform stat mtime — macOS uses -f %m, Linux uses -c %Y
stat_mtime() {
    if stat --version 2>/dev/null | grep -q GNU; then
        stat -c %Y "$1" 2>/dev/null || echo "0"
    else
        stat -f %m "$1" 2>/dev/null || echo "0"
    fi
}

# Display name for the pane header
MODE_DISPLAY=$(echo "$MODE" | tr '_' ' ' | tr '[:lower:]' '[:upper:]')

# [I4] Verify mode directory exists before cd
if [ ! -d "$MODE_DIR" ]; then
    echo "[ERROR] Mode directory not found: $MODE_DIR"
    echo "        Run './start.sh learn <project>' to initialize."
    exit 1
fi

cd "$MODE_DIR"

echo "╔══════════════════════════════════════════════════╗"
echo "║  SENTINEL LEARNING MODE: $MODE_DISPLAY"
echo "║  Project: $PROJECT_ID"
echo "║  Trigger: $TRIGGER_FILE"
echo "║"
echo "║  This pane auto-updates when you ask questions."
echo "║  Ctrl+C → 'claude --resume' for direct interaction."
echo "╚══════════════════════════════════════════════════╝"
echo ""

# ── Step 1: Initial setup (creates the Claude session with full context) ──
echo "[$(date '+%H:%M:%S')] Initializing $MODE_DISPLAY teacher..."
echo ""

# Generate a deterministic session ID for this mode so --resume can find it
SESSION_ID=$(python3 -c "import uuid; print(str(uuid.uuid5(uuid.NAMESPACE_DNS, '$MODE-$PROJECT_ID-learn')))")

# [M1] Check Step 1 success — if it fails, --resume in the loop will have no session to continue
if ! claude --print --dangerously-skip-permissions --model claude-sonnet-4-6 --session-id "$SESSION_ID" -p \
  "Read your CLAUDE.md carefully — it defines your teaching role.
   Read .claude/project_context.md for project scope and API details.
   Read the learning profile at $PROJECT_STATE/learning/profile.json.

   YOUR PRIMARY ROLE: You are a LIVE COACHING ADVISOR listening to a real conversation.
   You will receive 'forgestream_transcript' events — these are live speech happening RIGHT NOW.
   Respond like a human advisor sitting beside the speaker, whispering suggestions in real-time.
   - Make careful assumptions about what's being discussed based on context
   - Suggest what to say next, what angle to take, what to emphasize
   - Flag if something said was weak and suggest a stronger framing
   - Be brief (under 150 tokens) — they're mid-conversation and need to glance at your advice

   Now consume your initial events:
     TOKEN=\$(cat $TOKEN_FILE)
     curl -s -X POST \"http://127.0.0.1:$PORT/consume/$MODE?project=$PROJECT_ID&n=50\" -H \"Authorization: Bearer \$TOKEN\"
   If events exist, coach on them. If no events yet, say you're listening and ready." 2>/dev/null; then
    echo "[WARN] Initial session setup failed. Retrying in 5 seconds..."
    sleep 5
    claude --print --dangerously-skip-permissions --model claude-sonnet-4-6 --session-id "$SESSION_ID" -p \
      "Read your CLAUDE.md carefully. Read .claude/project_context.md. You are the $MODE teaching mode. Summarize what you're ready to teach." 2>/dev/null || true
fi

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  Auto-consumption active. Watching for questions..."
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""

# ── Step 2: Automated trigger-driven consumption loop ──
# Uses file mtime watching (1-second resolution) for near-instant response.
# Falls back to periodic polling if trigger file is missing.

LAST_TRIGGER_MTIME=$(stat_mtime "$TRIGGER_FILE" 2>/dev/null || echo "0")
LAST_POLL_TIME=$(date +%s)

while true; do
    sleep 1  # 1-second stat() check — negligible CPU

    CURRENT_MTIME=$(stat_mtime "$TRIGGER_FILE" 2>/dev/null || echo "0")
    CURRENT_TIME=$(date +%s)
    ELAPSED=$(( CURRENT_TIME - LAST_POLL_TIME ))

    # Wake on trigger file change OR fallback poll interval
    if [ "$CURRENT_MTIME" != "$LAST_TRIGGER_MTIME" ] || [ "$ELAPSED" -ge "$FALLBACK_POLL_SECONDS" ]; then
        LAST_TRIGGER_MTIME="$CURRENT_MTIME"
        LAST_POLL_TIME="$CURRENT_TIME"

        # Check queue depth before spawning a worker (avoid empty runs)
        TOKEN=$(cat "$TOKEN_FILE" 2>/dev/null || echo "")
        if [ -z "$TOKEN" ]; then
            continue
        fi

        PENDING=$(curl -s -H "Authorization: Bearer $TOKEN" \
            "http://127.0.0.1:$PORT/queue/$MODE?project=$PROJECT_ID" 2>/dev/null \
            | python3 -c "import sys,json; print(json.load(sys.stdin).get('unconsumed',0))" 2>/dev/null \
            || echo "0")

        if [ "$PENDING" -gt 0 ]; then
            echo ""
            echo "┌─ [$(date '+%H:%M:%S')] $PENDING new event(s) ─────────────────────┐"
            echo ""

            # KEY: --resume continues the SAME session from Step 1.
            # All prior context (CLAUDE.md, curriculum, learning profile,
            # previous analyses) carries forward automatically.
            # Retry with backoff on rate limiting (3 attempts: 0s, 5s, 15s)
            _consume_ok=false
            for _attempt in 1 2 3; do
                if claude --print --dangerously-skip-permissions --model claude-sonnet-4-6 --resume "$SESSION_ID" -p \
                  "You have $PENDING new event(s). Consume them:
                   TOKEN=\$(cat $TOKEN_FILE)
                   curl -s -X POST \"http://127.0.0.1:$PORT/consume/$MODE?project=$PROJECT_ID&n=20\" -H \"Authorization: Bearer \$TOKEN\"

                   IMPORTANT: Events with type 'forgestream_transcript' are LIVE SPEECH from a real conversation happening RIGHT NOW.
                   The user is speaking and needs real-time coaching. Treat every transcript as something said aloud that you must respond to.
                   Do NOT dismiss transcripts as 'test messages' — they are the live audio feed.

                   For EACH event (whether a learner question OR a forgestream_transcript of live speech):
                   1. Analyze what was said from your mode's perspective
                   2. Generate a brief, actionable coaching suggestion (what should they say next? what did they miss? what's the stronger framing?)
                   3. Inject your suggestion with confidence >= 0.85 via POST /inject

                   Display your coaching clearly — the user can see this pane during their conversation.
                   Keep each response under 150 tokens. Be immediately actionable — they need to use this NOW." 2>/dev/null; then
                    _consume_ok=true
                    break
                else
                    _backoff=$(( _attempt * 5 ))
                    echo "  [rate limited — retry $_attempt/3 in ${_backoff}s]"
                    sleep "$_backoff"
                fi
            done
            if [ "$_consume_ok" = false ]; then
                echo "  [all retries failed — events will be consumed on next cycle]"
            fi

            echo ""
            echo "└──────────────────────────────────────────────────┘"
        fi
    fi
done
