#!/bin/bash
# crowding_check.sh — standalone cron script (not part of daemon)
# Compares commit activity across registered projects vs sentinel itself
# Outputs plain text status to crowding_status.txt
# shellcheck source=../lib/env.sh
source "$(dirname "$0")/../lib/env.sh"

STATUS_FILE="$STATE_DIR/crowding_status.txt"
REGISTRY="$STATE_DIR/registry.json"
SENTINEL_DIR="$SENTINEL_HOME"

if [ ! -f "$REGISTRY" ]; then
    exit 0
fi

PROJECTS=$(python3 -c "
import json
reg = json.load(open('$REGISTRY'))
for path in reg:
    print(path)
")

NOW=$(date +%s)
TMP="${STATUS_FILE}.tmp"
> "$TMP"

ALERTS=""

for PROJECT_PATH in $PROJECTS; do
    [ -d "$PROJECT_PATH/.git" ] || continue
    PROJECT_NAME=$(basename "$PROJECT_PATH")
    COMMIT_COUNT=$(cd "$PROJECT_PATH" && git log --since='24 hours ago' --oneline 2>/dev/null | wc -l | tr -d ' ')
    LAST_COMMIT=$(cd "$PROJECT_PATH" && git log -1 --format='%ct' 2>/dev/null || echo 0)
    if [ "$LAST_COMMIT" -gt 0 ] 2>/dev/null; then
        HOURS_AGO=$(( (NOW - LAST_COMMIT) / 3600 ))
    else
        HOURS_AGO=999
    fi
    echo "$PROJECT_NAME: $COMMIT_COUNT commits/24h, last ${HOURS_AGO}h ago" >> "$TMP"
    if [ "$COMMIT_COUNT" -eq 0 ] && [ "$HOURS_AGO" -gt 24 ]; then
        ALERTS="${ALERTS}  WARNING: $PROJECT_NAME — no commits for ${HOURS_AGO}h\n"
    fi
done

SENTINEL_COMMITS=$(cd "$SENTINEL_DIR" && git log --since='24 hours ago' --oneline 2>/dev/null | wc -l | tr -d ' ')

{
    echo "=== Crowding Check $(date -u '+%Y-%m-%d %H:%M UTC') ==="
    cat "$TMP"
    echo "sentinel: $SENTINEL_COMMITS commits/24h"
    echo ""
    if [ -n "$ALERTS" ]; then
        printf "$ALERTS"
        if [ "$SENTINEL_COMMITS" -gt 5 ]; then
            echo ""
            echo "CROWDING DETECTED: sentinel has ${SENTINEL_COMMITS} commits while watched projects are idle."
            echo "Consider switching to a watched project for productive work."
        fi
    else
        echo "No crowding alerts."
    fi
} > "$STATUS_FILE"

rm -f "$TMP"

# Optional: macOS notification for severe crowding
if [ -n "$ALERTS" ] && [ "$SENTINEL_COMMITS" -gt 5 ]; then
    osascript -e "display notification \"Watched projects idle for 24h+ while sentinel has ${SENTINEL_COMMITS} commits\" with title \"Sentinel Crowding Alert\"" 2>/dev/null || true
fi
