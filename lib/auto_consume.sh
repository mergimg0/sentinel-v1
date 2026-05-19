#!/bin/bash
# auto_consume.sh — Sentinel mode-terminal multi-project event consumption loop.
#
# Extracted from lib/terminals.sh:140-212 (Phase 5 of dual-harness adapter).
# Runs after the initial interactive session ends; polls all watched projects,
# consumes pending events via a harness-aware continuation-prompt invocation.
#
# Harness branching (the "launcher" parametrization spec §6.5 calls for):
#   - SENTINEL_HARNESS=claude → `claude --continue -p "$prompt"` (claude
#     tracks session via cwd; --continue resumes the most recent).
#   - SENTINEL_HARNESS=codex  → `codex exec resume <session_id> "$prompt"`
#     where <session_id> is read from $terminal_dir/.codex/last_session.json
#     (written by lib/codex_session_capture.py). cwd must be terminal_dir
#     because resume doesn't accept -C.
#
# Required env (inherited from the launcher script):
#   SENTINEL_HARNESS         claude | codex
#   STATE_DIR                daemon state root (for token + project list)
#   SENTINEL_PORT            daemon port
#   SENTINEL_PROJECT_ID      home project (informational; loop iterates all)
#
# Tunables:
#   SENTINEL_POLL_INTERVAL   seconds between polls (default 300)
#   SENTINEL_MIN_EVENTS      minimum pending events to trigger consumption
#                            (default 10)

set -uo pipefail

# Resolve env defaults if launcher didn't pre-source env.sh.
: "${SENTINEL_HARNESS:=claude}"
: "${STATE_DIR:=$HOME/.claude/state/sentinel}"
: "${SENTINEL_PORT:=9100}"

MODE_UNDERSCORE=$(basename "$(pwd)" | tr '-' '_')
DAEMON_TOKEN_FILE="$STATE_DIR/daemon-token"
DAEMON_TOKEN=""
if [ -f "$DAEMON_TOKEN_FILE" ]; then
    DAEMON_TOKEN=$(cat "$DAEMON_TOKEN_FILE")
fi

trap 'exit 0' TERM INT
echo ""
echo "--- Interactive session ended. Starting multi-project consumption loop"
echo "    (harness=$SENTINEL_HARNESS interval=${SENTINEL_POLL_INTERVAL:-300}s) ---"
echo ""

# Build the harness-specific continuation invocation.
_run_continuation() {
    local consume_project="$1"
    local pending_count="$2"
    local prompt="You have $pending_count unconsumed events for project $consume_project. Consume and analyze them. IMPORTANT: All /inject, /adopt, /dismiss API calls MUST include \"project\":\"$consume_project\" in the request body. Do NOT use \$SENTINEL_PROJECT_ID — use exactly $consume_project. Focus on high-signal user_prompt and post_tool events. STALENESS WARNING: Events older than 1 hour may be outdated — note timestamps and flag stale insights as low-confidence. For findings with confidence >= 0.85, auto-inject via POST /inject with project=$consume_project. Read the auth token from \${STATE_DIR:-\$HOME/.claude/state/sentinel}/daemon-token (use Bash: cat) and include it as Authorization: Bearer <token> header in all curl calls to 127.0.0.1:${SENTINEL_PORT}."

    case "$SENTINEL_HARNESS" in
      codex)
        local last_session_file="$(pwd)/.codex/last_session.json"
        local resume_id=""
        if [ -f "$last_session_file" ]; then
            resume_id=$(python3 -c "import json,sys; \
print(json.load(open(sys.argv[1])).get('session_id',''))" \
                "$last_session_file" 2>/dev/null || true)
        fi
        if [ -n "$resume_id" ]; then
            codex exec resume \
                --skip-git-repo-check \
                --dangerously-bypass-approvals-and-sandbox \
                "$resume_id" "$prompt"
            # Refresh capture after each cycle so the loop never loses
            # the latest rollout's session_id.
            local capture="$SENTINEL_HOME/lib/codex_session_capture.py"
            if [ -f "$capture" ]; then
                python3 "$capture" "$(pwd)" "${consume_project}" "${MODE_UNDERSCORE}" 2>/dev/null || true
            fi
        else
            # No prior session — log and skip rather than start a fresh
            # session here. Cycle 1 should have run via launcher_codex.sh
            # which writes last_session.json on completion. If we're in
            # auto_consume.sh without one, something upstream failed.
            echo "[$(date)] auto_consume: no last_session.json under $(pwd); skipping" >&2
            echo "    (cycle 1 launcher_codex.sh should have populated it; check codex_bridge_errors.jsonl)" >&2
            return 0
        fi
        ;;
      *)  # claude (default)
        CLAUDE_PROJECT_DIR=/usr/local/etc/claude-headless \
            claude --dangerously-skip-permissions --continue -p "$prompt"
        ;;
    esac
}

while true; do
    sleep "${SENTINEL_POLL_INTERVAL:-300}"

    # Guard: skip if another harness process is already running here.
    case "$SENTINEL_HARNESS" in
      codex)
        if pgrep -f "codex exec" > /dev/null 2>&1; then
            continue
        fi
        ;;
      *)
        if pgrep -f "claude.*--dangerously" > /dev/null 2>&1; then
            continue
        fi
        ;;
    esac

    # Refresh token in case daemon restarted
    if [ -f "$DAEMON_TOKEN_FILE" ]; then
        DAEMON_TOKEN=$(cat "$DAEMON_TOKEN_FILE")
    fi

    # Fetch all registered projects from daemon
    PROJECTS_JSON=$(curl -s -H "Authorization: Bearer ${DAEMON_TOKEN}" "http://127.0.0.1:${SENTINEL_PORT}/projects" 2>/dev/null)
    if [ -z "$PROJECTS_JSON" ]; then
        continue
    fi
    PROJECT_IDS=$(echo "$PROJECTS_JSON" | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
    for pid in d.get('projects', {}).keys():
        print(pid)
except:
    pass
" 2>/dev/null)
    if [ -z "$PROJECT_IDS" ]; then
        continue
    fi

    # Iterate each project, consume if events pending
    for CONSUME_PROJECT in $PROJECT_IDS; do
        # Guard again: previous consumption may have spawned a long session
        case "$SENTINEL_HARNESS" in
          codex)
            if pgrep -f "codex exec" > /dev/null 2>&1; then break; fi
            ;;
          *)
            if pgrep -f "claude.*--dangerously" > /dev/null 2>&1; then break; fi
            ;;
        esac

        QUEUE_JSON=$(curl -s -H "Authorization: Bearer ${DAEMON_TOKEN}" "http://127.0.0.1:${SENTINEL_PORT}/queue/${MODE_UNDERSCORE}?project=${CONSUME_PROJECT}" 2>/dev/null)
        if [ -z "$QUEUE_JSON" ]; then
            continue
        fi
        VALID=$(echo "$QUEUE_JSON" | python3 -c "import sys,json; json.load(sys.stdin); print('ok')" 2>/dev/null)
        if [ "$VALID" != "ok" ]; then
            continue
        fi
        PENDING=$(echo "$QUEUE_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin).get('unconsumed',0))" 2>/dev/null || echo "0")

        if [ "$PENDING" -gt "${SENTINEL_MIN_EVENTS:-10}" ]; then
            echo "[$(date)] Consuming $PENDING events for project $CONSUME_PROJECT..."
            _run_continuation "$CONSUME_PROJECT" "$PENDING"
        fi
    done
done
