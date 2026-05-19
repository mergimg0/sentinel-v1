#!/bin/bash
# Sentinel shutdown — stop daemon, snapshot recording data, optionally kill tmux
#
# Usage:
#   ./stop.sh           # Stop daemon + snapshot recording
#   ./stop.sh --all     # Stop daemon + kill tmux session + snapshot

set -euo pipefail

# shellcheck source=lib/env.sh
source "$(dirname "$0")/lib/env.sh"

DAEMON_PID_FILE="$STATE_DIR/daemon-${SENTINEL_PORT}.pid"
SESSION_NAME="sentinel"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log() { echo -e "${GREEN}[sentinel]${NC} $1"; }
warn() { echo -e "${YELLOW}[sentinel]${NC} $1"; }

# --- Snapshot Recording ---

snapshot_recording() {
    local recording_file="$STATE_DIR/current_recording.txt"
    if [ ! -f "$recording_file" ]; then
        return 0
    fi

    local session_dir
    session_dir=$(cat "$recording_file")
    if [ ! -d "$session_dir" ]; then
        return 0
    fi

    log "Snapshotting session recording to: $session_dir"

    # Snapshot post-session GRPO state
    for mode in prompt_forge orange_team insight_miner; do
        local sos_file="$STATE_DIR/modes/$mode/sos_state.json"
        if [ -f "$sos_file" ]; then
            cp "$sos_file" "$session_dir/${mode}_sos_after.json"
        fi
    done

    # Count post-session events for delta
    for mode in prompt_forge orange_team insight_miner; do
        local events_file="$STATE_DIR/modes/$mode/events.jsonl"
        if [ -f "$events_file" ]; then
            wc -l < "$events_file" > "$session_dir/${mode}_event_count_after.txt"
        fi
    done

    # Copy daemon log
    if [ -f "$STATE_DIR/daemon.log" ]; then
        cp "$STATE_DIR/daemon.log" "$session_dir/daemon.log"
    fi

    # Copy session context snapshot
    if [ -f "$STATE_DIR/session_context.json" ]; then
        cp "$STATE_DIR/session_context.json" "$session_dir/session_context_final.json"
    fi

    # Copy GRPO trajectories
    if [ -f "$STATE_DIR/grpo/trajectories.jsonl" ]; then
        cp "$STATE_DIR/grpo/trajectories.jsonl" "$session_dir/trajectories.jsonl"
    fi

    # Record end time
    local manifest="$session_dir/manifest.json"
    if [ -f "$manifest" ]; then
        python3 -c "
import json, datetime
m = json.load(open('$manifest'))
m['ended'] = datetime.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')
json.dump(m, open('$manifest', 'w'), indent=2)
" 2>/dev/null || true
    fi

    # Summary
    log "Recording summary:"
    for mode in prompt_forge orange_team insight_miner; do
        local before=0 after=0
        [ -f "$session_dir/${mode}_event_count_before.txt" ] && before=$(cat "$session_dir/${mode}_event_count_before.txt" | tr -d ' ')
        [ -f "$session_dir/${mode}_event_count_after.txt" ] && after=$(cat "$session_dir/${mode}_event_count_after.txt" | tr -d ' ')
        local delta=$((after - before))
        echo "  $mode: $delta new events"
    done

    rm -f "$recording_file"
}

# --- Stop Daemon ---

stop_daemon() {
    if [ -f "$DAEMON_PID_FILE" ]; then
        local pid
        pid=$(cat "$DAEMON_PID_FILE")
        if kill -0 "$pid" 2>/dev/null; then
            log "Stopping daemon (PID $pid)..."
            kill -TERM "$pid"
            # Wait for clean shutdown (max 5s)
            local attempts=0
            while [ $attempts -lt 50 ] && kill -0 "$pid" 2>/dev/null; do
                sleep 0.1
                attempts=$((attempts + 1))
            done
            if kill -0 "$pid" 2>/dev/null; then
                warn "Daemon didn't stop gracefully, sending SIGKILL"
                kill -9 "$pid" 2>/dev/null || true
            fi
            log "Daemon stopped"
        else
            warn "Daemon PID $pid not running (stale PID file)"
            rm -f "$DAEMON_PID_FILE"
        fi
    else
        warn "No daemon PID file found"
    fi
}

# --- Kill tmux ---

kill_tmux() {
    if tmux has-session -t "$SESSION_NAME" 2>/dev/null; then
        log "Killing tmux session: $SESSION_NAME"
        tmux kill-session -t "$SESSION_NAME"
    fi
}

# --- Kill mode terminal processes ---

kill_mode_terminals() {
    local killed=0
    for pid in $(pgrep -f "/tmp/sentinel-launch-" 2>/dev/null); do
        kill -TERM "$pid" 2>/dev/null && killed=$((killed + 1))
    done
    if [ "$killed" -gt 0 ]; then
        log "Killed $killed mode terminal process(es)"
    else
        log "No mode terminal processes found"
    fi
}

# --- Clean up generated project context files (legacy + new) ---

clean_project_context() {
    local sentinel_home="$SENTINEL_HOME"
    # Legacy: shared mode dir context files
    for mode_dir in coach orange-team prompt-forge insight-miner idea-reactor arch-sentinel token-economist; do
        local ctx="$sentinel_home/modes/$mode_dir/.claude/project_context.md"
        if [ -f "$ctx" ]; then
            rm -f "$ctx"
        fi
    done
    log "Cleaned project context files"
}

# --- Main ---

kill_mode_terminals
snapshot_recording
stop_daemon
clean_project_context

if [ "${1:-}" = "--all" ]; then
    kill_tmux
fi

log "Sentinel stopped."
