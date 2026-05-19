#!/bin/bash
# Sentinel status — check daemon, hooks, mode queues, GRPO state
#
# Usage: ./status.sh

set -euo pipefail

# shellcheck source=lib/env.sh
source "$(dirname "$0")/lib/env.sh"

DAEMON_PID_FILE="$STATE_DIR/daemon-${SENTINEL_PORT}.pid"

MODES=()
while IFS= read -r mode; do
    MODES+=("$mode")
done < <(
    cd "$(dirname "$0")" && python3 - <<'PY'
import config
for mode in config.ALL_MODES:
    print(mode)
PY
)

GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

echo -e "${CYAN}=== SENTINEL STATUS ===${NC}"
echo ""

# Daemon
echo -e "${CYAN}Daemon:${NC}"
if [ -f "$DAEMON_PID_FILE" ] && kill -0 "$(cat "$DAEMON_PID_FILE")" 2>/dev/null; then
    pid=$(cat "$DAEMON_PID_FILE")
    health=$(curl -sf "http://127.0.0.1:$SENTINEL_PORT/health" 2>/dev/null || echo '{"status":"unreachable"}')
    turn_count=$(echo "$health" | python3 -c "import sys,json; print(json.load(sys.stdin).get('turn_count',0))" 2>/dev/null || echo "?")
    echo -e "  ${GREEN}RUNNING${NC} (PID $pid, turns: $turn_count)"
else
    echo -e "  ${RED}STOPPED${NC}"
fi
echo ""

# Mode queues
echo -e "${CYAN}Mode Queues:${NC}"
TOKEN_FILE="$STATE_DIR/daemon-token"
for mode in "${MODES[@]}"; do
    events_file="$STATE_DIR/modes/$mode/events.jsonl"
    count=0
    if [ -f "$events_file" ]; then
        count=$((count + $(wc -l < "$events_file" | tr -d ' ')))
    fi
    if [ -d "$STATE_DIR/projects" ]; then
        for project_events in "$STATE_DIR"/projects/*/modes/"$mode"/events.jsonl; do
            if [ -f "$project_events" ]; then
                count=$((count + $(wc -l < "$project_events" | tr -d ' ')))
            fi
        done
    fi
    # Get unconsumed count from daemon if running
    unconsumed=""
    if [ -f "$DAEMON_PID_FILE" ] && kill -0 "$(cat "$DAEMON_PID_FILE")" 2>/dev/null && [ -f "$TOKEN_FILE" ]; then
        q_json=$(curl -sf -H "Authorization: Bearer $(cat "$TOKEN_FILE")" "http://127.0.0.1:$SENTINEL_PORT/queue/$mode" 2>/dev/null || echo "")
        if [ -n "$q_json" ]; then
            unconsumed=$(python3 -c "import json,sys; print(json.loads(sys.argv[1]).get('unconsumed',0))" "$q_json" 2>/dev/null || echo "")
        fi
    fi
    if [ -n "$unconsumed" ]; then
        last_consumed=$(python3 -c "
import json, sys
from datetime import datetime, timezone
d = json.loads(sys.argv[1])
ts = d.get('last_consumed_at')
if ts:
    dt = datetime.fromisoformat(ts)
    ago = datetime.now(timezone.utc) - dt
    h, m = divmod(int(ago.total_seconds()) // 60, 60)
    d_days = ago.days
    if d_days > 0:
        print(f'{d_days}d {h}h ago')
    elif h > 0:
        print(f'{h}h {m}m ago')
    else:
        print(f'{m}m ago')
else:
    print('never')
" "$q_json" 2>/dev/null || echo "?")
        echo -e "  $mode: $count total, ${YELLOW}$unconsumed unconsumed${NC} (last: $last_consumed)"
    else
        echo "  $mode: $count events"
    fi
done
echo ""

# GRPO state (D12 fix: read per-project SOS state, not global)
echo -e "${CYAN}GRPO State:${NC}"
if [ -f "$DAEMON_PID_FILE" ] && kill -0 "$(cat "$DAEMON_PID_FILE")" 2>/dev/null && [ -f "$TOKEN_FILE" ]; then
    heartbeat=$(curl -sf -H "Authorization: Bearer $(cat "$TOKEN_FILE")" \
        "http://127.0.0.1:$SENTINEL_PORT/grpo/heartbeat" 2>/dev/null || echo "")
    if [ -n "$heartbeat" ]; then
        python3 -c "
import json, sys
data = json.loads(sys.argv[1])
modes = data.get('modes', data)  # unwrap if nested under 'modes' key
for mode in sorted(modes.keys()):
    info = modes[mode]
    if not isinstance(info, dict):
        continue
    it = info.get('iteration', 0)
    gap = info.get('convergence_gap', 1.0)
    phase = info.get('phase', info.get('current_phase', 'unknown'))
    print(f'  {mode}: iteration={it}, gap={gap:.4f}, phase={phase}')
" "$heartbeat" 2>/dev/null || echo "  (parse error)"
    else
        echo "  (daemon unreachable — falling back to per-project files)"
        # Fallback: iterate known project dirs
        if [ -d "$STATE_DIR/projects" ]; then
            for proj_dir in "$STATE_DIR/projects"/*/; do
                proj_id=$(basename "$proj_dir")
                echo -e "  ${YELLOW}$proj_id:${NC}"
                for mode in "${MODES[@]}"; do
                    sos_file="$proj_dir/modes/$mode/sos_state.json"
                    if [ -f "$sos_file" ]; then
                        iteration=$(python3 -c "import json; print(json.load(open('$sos_file')).get('iteration',0))" 2>/dev/null || echo "?")
                        gap=$(python3 -c "import json; print(f'{json.load(open(\"$sos_file\")).get(\"convergence_gap\",1.0):.4f}')" 2>/dev/null || echo "?")
                        echo "    $mode: iteration=$iteration, gap=$gap"
                    fi
                done
            done
        else
            echo "  no project state found"
        fi
    fi
else
    echo "  (daemon stopped)"
fi
echo ""

# Pending injections (D10 fix: read per-project, not global)
echo -e "${CYAN}Pending Injections:${NC}"
found_pending=false
if [ -d "$STATE_DIR/projects" ]; then
    for proj_dir in "$STATE_DIR/projects"/*/; do
        proj_id=$(basename "$proj_dir")
        inj_file="$proj_dir/pending_injections.jsonl"
        if [ -f "$inj_file" ] && [ -s "$inj_file" ]; then
            count=$(wc -l < "$inj_file" | tr -d ' ')
            echo "  $proj_id: $count pending"
            found_pending=true
        fi
    done
fi
if [ "$found_pending" = false ]; then
    echo "  none"
fi
echo ""

# Recording
echo -e "${CYAN}Recording:${NC}"
rec_file="$STATE_DIR/current_recording.txt"
if [ -f "$rec_file" ]; then
    echo "  Active: $(cat "$rec_file")"
else
    echo "  Not recording"
fi
echo ""

# Active projects
echo -e "${CYAN}Projects:${NC}"
TOKEN_FILE="$STATE_DIR/daemon-token"
if [ -f "$DAEMON_PID_FILE" ] && kill -0 "$(cat "$DAEMON_PID_FILE")" 2>/dev/null && [ -f "$TOKEN_FILE" ]; then
    TOKEN=$(cat "$TOKEN_FILE")
    projects_json=$(curl -sf -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:$SENTINEL_PORT/projects" 2>/dev/null || echo "")
    if [ -n "$projects_json" ]; then
        python3 -c "
import json, sys
data = json.loads(sys.argv[1])
for pid, info in data.get('projects', {}).items():
    active = '${GREEN}ACTIVE${NC}' if info['active'] else '${YELLOW}inactive${NC}'
    print(f'  {pid}: {active} ({info[\"interactions\"]} interactions)')
" "$projects_json" 2>/dev/null | while IFS= read -r line; do echo -e "$line"; done
    else
        echo "  (daemon unreachable)"
    fi
else
    echo "  (daemon stopped)"
fi
echo ""

# tmux
echo -e "${CYAN}tmux:${NC}"
if tmux has-session -t sentinel 2>/dev/null; then
    pane_count=$(tmux list-panes -t sentinel 2>/dev/null | wc -l | tr -d ' ')
    echo -e "  ${GREEN}Session active${NC} ($pane_count panes)"
else
    echo "  No session"
fi
