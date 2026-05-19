# --- Data Recording Setup ---

# Defensive env sourcing — idempotent. Ensures STATE_DIR / SENTINEL_PORT
# are set even if this file is sourced from a context that didn't pre-source.
# shellcheck source=env.sh
source "$(dirname "${BASH_SOURCE[0]}")/env.sh"

setup_recording() {
    local session_dir="$STATE_DIR/recordings/$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$session_dir"

    cat > "$session_dir/manifest.json" << EOFMANIFEST
{
    "started": "$(date -u +%FT%TZ)",
    "daemon_log": "$DAEMON_LOG",
    "event_queues": {
        "prompt_forge": "$STATE_DIR/modes/prompt_forge/events.jsonl",
        "orange_team": "$STATE_DIR/modes/orange_team/events.jsonl",
        "insight_miner": "$STATE_DIR/modes/insight_miner/events.jsonl"
    },
    "grpo_trajectories": "$STATE_DIR/grpo/trajectories.jsonl",
    "braintrust_hook_log": "$HOME/.claude/state/braintrust_hook.log",
    "session_context": "$STATE_DIR/session_context.json",
    "session_signal": "$STATE_DIR/session_signal.json"
}
EOFMANIFEST

    for mode in prompt_forge orange_team insight_miner; do
        local sos_file="$STATE_DIR/modes/$mode/sos_state.json"
        if [ -f "$sos_file" ]; then
            cp "$sos_file" "$session_dir/${mode}_sos_before.json"
        fi
        local events_file="$STATE_DIR/modes/$mode/events.jsonl"
        if [ -f "$events_file" ]; then
            wc -l < "$events_file" > "$session_dir/${mode}_event_count_before.txt"
        else
            echo "0" > "$session_dir/${mode}_event_count_before.txt"
        fi
    done

    log "Recording session data to: $session_dir"
    echo "$session_dir" > "$STATE_DIR/current_recording.txt"
}

