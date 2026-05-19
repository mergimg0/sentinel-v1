#!/bin/bash
# Sentinel startup — daemon + individual Terminal.app windows
#
# Usage:
#   ./start.sh              # Full: daemon + recording + open all terminal windows
#   ./start.sh daemon       # Daemon only
#   ./start.sh mode <name>  # Single mode terminal (prompt_forge|orange_team|insight_miner|coach)
#   ./start.sh tmux         # Legacy tmux layout (if preferred)
#
# Each mode opens in its own Terminal.app window — normal scrolling, resizing, Cmd-Tab.

set -euo pipefail

# Resolve harness/state/port/home from env (defaults: claude harness).
# shellcheck source=lib/env.sh
source "$(dirname "$0")/lib/env.sh"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

log() { echo -e "${GREEN}[sentinel]${NC} $1"; }
warn() { echo -e "${YELLOW}[sentinel]${NC} $1"; }
err() { echo -e "${RED}[sentinel]${NC} $1" >&2; }

# --- Sourced Modules ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/lib/daemon.sh"
source "$SCRIPT_DIR/lib/recording.sh"
source "$SCRIPT_DIR/lib/terminals.sh"
source "$SCRIPT_DIR/lib/watch.sh"

# --- Main ---

case "${1:-full}" in
    daemon)
        start_daemon
        ;;
    watch)
        project_path="${2:-$(pwd)}"
        force_flag="${3:-}"
        watch_project "$project_path" "$force_flag"
        ;;
    refresh-hooks)
        SENTINEL_REFRESHING_HOOKS=1 refresh_registered_project_hooks
        ;;
    unwatch)
        project_path="${2:-$(pwd)}"
        unwatch_project "$project_path"
        ;;
    launch-mode)
        # Invoked by slash commands to spawn a mode terminal from the caller's
        # session. Resolves the project dir correctly (so Claude's cwd leaks
        # don't bake the wrong path into the launcher) and uses osascript to
        # reliably open a visible Terminal window even if Terminal.app is
        # already running.
        mode_name="${2:-}"
        if [ -z "$mode_name" ]; then
            err "Usage: ./start.sh launch-mode <prompt_forge|orange_team|insight_miner|coach|idea_reactor|arch_sentinel|token_economist|red_team|loop_worker> [project_path]"
            exit 1
        fi
        mode_dir="$SENTINEL_HOME/modes/$mode_name"
        if [ ! -d "$mode_dir" ]; then
            err "Mode '$mode_name' not found at $mode_dir"
            exit 1
        fi
        # Resolve project: explicit arg > $CLAUDE_PROJECT_DIR > $(pwd). Claude
        # Code sets $CLAUDE_PROJECT_DIR to the session's primary working dir;
        # pwd alone is unreliable because Bash tool cwd can leak across runs.
        project_path="${3:-${CLAUDE_PROJECT_DIR:-$(pwd)}}"
        if [ ! -d "$project_path" ]; then
            err "Project path does not exist: $project_path"
            exit 1
        fi
        # Snapshot before start_daemon — defends against caller-scope clobbers
        # if anything we call later reuses the `project_path` name.
        launch_target="$project_path"
        start_daemon
        launcher="/tmp/sentinel-launch-${mode_name}.sh"
        # %q shell-quotes each arg so paths with spaces/quotes survive.
        printf '#!/bin/bash\nexec %q mode %q %q\n' \
            "$SENTINEL_HOME/start.sh" "$mode_name" "$launch_target" > "$launcher"
        chmod +x "$launcher"
        # osascript activates Terminal AND runs the script in a new window —
        # `open -a Terminal` is silent when Terminal.app is already running.
        if ! osascript \
                -e 'tell application "Terminal" to activate' \
                -e "tell application \"Terminal\" to do script \"$launcher\"" \
                >/dev/null 2>&1; then
            err "Failed to open Terminal for mode: $mode_name"
            exit 1
        fi
        log "Opened Terminal for $mode_name (project: $launch_target)"
        ;;
    mode)
        mode_name="${2:-}"
        if [ -z "$mode_name" ]; then
            err "Usage: ./start.sh mode <prompt_forge|orange_team|insight_miner|coach|idea_reactor|arch_sentinel|token_economist|red_team|loop_worker>"
            exit 1
        fi
        mode_dir="$SENTINEL_HOME/modes/$mode_name"
        if [ ! -d "$mode_dir" ]; then
            err "Mode '$mode_name' not found at $mode_dir"
            exit 1
        fi
        start_daemon
        resolve_project_for_terminals "${3:-$(pwd)}" || exit 1
        terminal_dir=$(setup_terminal_dir "$mode_name" "$mode_dir" "$PROJECT_PATH" "$PROJECT_ID" "$PROJECT_STATE" "$SENTINEL_PORT")
        log "Starting mode terminal: $mode_name (project: $PROJECT_ID)"
        log "Working dir: $terminal_dir"
        cd "$terminal_dir"
        export SENTINEL_PROJECT="$PROJECT_PATH"
        export SENTINEL_PROJECT_ID="$PROJECT_ID"
        export SENTINEL_PORT="$SENTINEL_PORT"
        export BRAINTRUST_API_KEY="${BRAINTRUST_API_KEY:-}"
        clear
        echo "=== SENTINEL: $(echo "$mode_name" | tr '_' ' ' | tr '[:lower:]' '[:upper:]') [$PROJECT_ID] ==="
        echo "Project: $PROJECT_PATH"
        echo "Working dir: $terminal_dir"
        echo ""
        # Phase 5: route through harness-aware launcher. Defaults to claude
        # via lib/env.sh; SENTINEL_HARNESS=codex picks launcher_codex.sh.
        exec "$SENTINEL_HOME/lib/launcher_${SENTINEL_HARNESS}.sh" \
            "$terminal_dir" "$PROJECT_PATH" "$mode_name"
        ;;
    hive)
        start_daemon
        project_path="${2:-$(pwd)}"
        log "Starting Hive orchestrator for: $project_path"
        log "Draining batch queue → worktree workers → verify → graduate"
        cd "$SENTINEL_HOME"
        python3 hive_orchestrator.py "$project_path"
        ;;
    watch-modes)
        watch_all_modes
        ;;
    tmux)
        start_daemon
        setup_recording
        create_tmux_layout
        ;;
    full|"")
        start_daemon
        resolve_project_for_terminals "${2:-}" || exit 1
        setup_recording
        open_all_terminals
        watch_all_modes  # Self-observation: wire mode terminals into daemon
        ;;
    learn)
        project_path="${2:-$(pwd)}"
        subject="${3:-}"
        start_daemon
        source "$SCRIPT_DIR/lib/learn.sh"
        create_learning_layout "$project_path" "$subject"
        ;;
    research-b)
        project_path="${2:-$(pwd)}"
        # Check daemon is running — do NOT start it (avoids port collision)
        if ! curl -sf "http://127.0.0.1:$SENTINEL_PORT/health" >/dev/null 2>&1; then
            err "Daemon not running on port $SENTINEL_PORT. Start it first: ./start.sh daemon"
            exit 1
        fi
        log "Starting Research Scout (B-mode) for $project_path"
        cd "$SENTINEL_HOME"
        nohup python3 research_loop_b.py --project "$project_path" \
            >> "$STATE_DIR/research_b.log" 2>&1 &
        echo $! > "$STATE_DIR/research_b.pid"
        log "Research Scout (B-mode) started (PID $!)"
        ;;
    research-c)
        project_path="${2:-$(pwd)}"
        # Check daemon is running — do NOT start it (avoids port collision)
        if ! curl -sf "http://127.0.0.1:$SENTINEL_PORT/health" >/dev/null 2>&1; then
            err "Daemon not running on port $SENTINEL_PORT. Start it first: ./start.sh daemon"
            exit 1
        fi
        log "Starting Research Synthesizer (C-mode) for $project_path"
        cd "$SENTINEL_HOME"
        nohup python3 research_loop_c.py --project "$project_path" \
            >> "$STATE_DIR/research_c.log" 2>&1 &
        echo $! > "$STATE_DIR/research_c.pid"
        log "Research Synthesizer (C-mode) started (PID $!)"
        ;;
    research-all)
        project_path="${2:-$(pwd)}"
        # Check daemon is running — do NOT start it (avoids port collision)
        if ! curl -sf "http://127.0.0.1:$SENTINEL_PORT/health" >/dev/null 2>&1; then
            err "Daemon not running on port $SENTINEL_PORT. Start it first: ./start.sh daemon"
            exit 1
        fi
        "$0" research-b "$project_path"
        "$0" research-c "$project_path"
        log "All research tiers started (A=existing, B=scout, C=synthesizer)"
        ;;
    research-status)
        echo -e "${CYAN}=== A-MODE (Deep Dive) ===${NC}"
        curl -s "http://localhost:${SENTINEL_PORT}/research/status" 2>/dev/null | python3 -m json.tool 2>/dev/null || echo "  (not available)"
        echo -e "${CYAN}=== B-MODE (Scout) ===${NC}"
        curl -s "http://localhost:${SENTINEL_PORT}/research/harvester/status" 2>/dev/null | python3 -m json.tool 2>/dev/null || {
            if [ -f "$STATE_DIR/research_b.pid" ] && kill -0 "$(cat "$STATE_DIR/research_b.pid")" 2>/dev/null; then
                echo "  Status: running (PID $(cat "$STATE_DIR/research_b.pid")) — daemon API unavailable"
            else
                echo "  Status: stopped"
            fi
        }
        echo -e "${CYAN}=== C-MODE (Synthesizer) ===${NC}"
        curl -s "http://localhost:${SENTINEL_PORT}/research/synthesizer/status" 2>/dev/null | python3 -m json.tool 2>/dev/null || {
            if [ -f "$STATE_DIR/research_c.pid" ] && kill -0 "$(cat "$STATE_DIR/research_c.pid")" 2>/dev/null; then
                echo "  Status: running (PID $(cat "$STATE_DIR/research_c.pid")) — daemon API unavailable"
            else
                echo "  Status: stopped"
            fi
        }
        echo -e "${CYAN}=== INBOX ===${NC}"
        curl -s "http://localhost:${SENTINEL_PORT}/research/inbox/stats" 2>/dev/null | python3 -m json.tool 2>/dev/null || {
            inbox_count=$(find "${2:-.}/.research/inbox/b/" -name "*.jsonl" -not -name ".tmp-*" 2>/dev/null | wc -l | tr -d ' ')
            echo "  JSONL files: $inbox_count (daemon API unavailable — showing file count only)"
        }
        ;;
    research-stop-b)
        touch "$STATE_DIR/RESEARCH_B_STOP"
        log "B-mode kill switch set"
        [ -f "$STATE_DIR/research_b.pid" ] && kill "$(cat "$STATE_DIR/research_b.pid")" 2>/dev/null && log "B-mode process killed"
        ;;
    research-stop-c)
        touch "$STATE_DIR/RESEARCH_C_STOP"
        log "C-mode kill switch set"
        [ -f "$STATE_DIR/research_c.pid" ] && kill "$(cat "$STATE_DIR/research_c.pid")" 2>/dev/null && log "C-mode process killed"
        ;;
    thinking-status)
        echo -e "${CYAN}=== THINKING ARCHIVE ===${NC}"
        curl -s -H "Authorization: Bearer $(cat "$STATE_DIR/daemon-token" 2>/dev/null)" \
            "http://localhost:${SENTINEL_PORT}/thinking/stats" 2>/dev/null | python3 -m json.tool 2>/dev/null || echo "  (not available)"
        echo -e "${CYAN}=== LONGEST BLOCKS (top 10) ===${NC}"
        curl -s -H "Authorization: Bearer $(cat "$STATE_DIR/daemon-token" 2>/dev/null)" \
            "http://localhost:${SENTINEL_PORT}/thinking/blocks?n=10&min_length=500" 2>/dev/null | python3 -c "
import sys, json
try:
    data = json.load(sys.stdin)
    for b in data.get('blocks', []):
        print(f\"  [{b.get('chars',0):,} chars] {b.get('text','')[:120]}...\")
except: print('  (parse error)')
" 2>/dev/null || echo "  (not available)"
        echo -e "${CYAN}=== PROXY BLOCKS ===${NC}"
        curl -s -H "Authorization: Bearer $(cat "$STATE_DIR/daemon-token" 2>/dev/null)" \
            "http://localhost:${SENTINEL_PORT}/thinking/proxy?n=5" 2>/dev/null | python3 -m json.tool 2>/dev/null || echo "  (not available)"
        ;;
    launch-mode-standalone)
        # Standalone red_team: no project binding; --goal pre-declared via /red_team/declare_goal.
        # Usage: ./start.sh launch-mode-standalone red_team --goal "<goal text>"
        mode_name="${2:-}"
        if [ "$mode_name" != "red_team" ]; then
            err "launch-mode-standalone is only supported for red_team"
            exit 1
        fi
        goal_text=""
        shift 2
        while [ "$#" -gt 0 ]; do
            case "$1" in
                --goal) goal_text="${2:-}"; shift 2 ;;
                *) shift ;;
            esac
        done
        if [ -z "$goal_text" ]; then
            err "--goal is required for standalone red_team. Goal text must be ≥50 chars and contain a verifiable noun."
            exit 1
        fi
        start_daemon
        # Pre-declare the goal via /red_team/declare_goal (no project → standalone)
        token=$(cat "$STATE_DIR/daemon-token")
        sid="rt-standalone-$(uuidgen 2>/dev/null || python3 -c 'import uuid; print(uuid.uuid4().hex)')"
        decl=$(curl -s -X POST "http://127.0.0.1:$SENTINEL_PORT/red_team/declare_goal" \
            -H "Authorization: Bearer $token" -H "Content-Type: application/json" \
            -d "{\"session_id\":\"$sid\",\"goal_text\":$(python3 -c "import json,sys; print(json.dumps(sys.argv[1]))" "$goal_text")}")
        accepted=$(echo "$decl" | python3 -c "import sys,json; print(json.load(sys.stdin).get('accepted',False))" 2>/dev/null)
        if [ "$accepted" != "True" ]; then
            err "Goal rejected: $decl"
            exit 1
        fi
        log "Goal pre-declared (standalone) session_id=$sid"
        # Spawn the red_team terminal in the sentinel project (no project binding for the gate's purposes,
        # but terminal needs a working dir).
        launch_target="$SENTINEL_HOME"
        launcher="/tmp/sentinel-launch-red_team-standalone.sh"
        printf '#!/bin/bash\nexport RED_TEAM_STANDALONE_SESSION_ID=%q\nexec %q mode red_team %q\n' \
            "$sid" "$SENTINEL_HOME/start.sh" "$launch_target" > "$launcher"
        chmod +x "$launcher"
        if ! osascript \
                -e 'tell application "Terminal" to activate' \
                -e "tell application \"Terminal\" to do script \"$launcher\"" \
                >/dev/null 2>&1; then
            err "Failed to open Terminal for red_team standalone"
            exit 1
        fi
        log "Opened Terminal for red_team-standalone (session_id=$sid)"
        ;;
    *)
        err "Unknown command: $1"
        echo "Usage: ./start.sh [daemon|watch [path]|refresh-hooks|unwatch [path]|mode <name>|launch-mode <name> [path]|launch-mode-standalone red_team --goal <text>|hive [path]|learn [path]|research-b|research-c|research-all|research-status|research-stop-b|research-stop-c|thinking-status|tmux|full]"
        exit 1
        ;;
esac
