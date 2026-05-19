# --- Daemon Management ---

# Defensive env sourcing — idempotent. Ensures STATE_DIR / SENTINEL_PORT
# are set even if this file is sourced directly by tests.
# shellcheck source=env.sh
source "$(dirname "${BASH_SOURCE[0]}")/env.sh"

DAEMON_PID_FILE="$STATE_DIR/daemon-${SENTINEL_PORT}.pid"
DAEMON_LOG="$STATE_DIR/daemon-${SENTINEL_PORT}.log"

if ! declare -F log >/dev/null 2>&1; then
    log() { echo "[sentinel] $1"; }
fi
if ! declare -F warn >/dev/null 2>&1; then
    warn() { echo "[sentinel] $1" >&2; }
fi
if ! declare -F err >/dev/null 2>&1; then
    err() { echo "[sentinel] $1" >&2; }
fi

_sentinel_acquire_lock() {
    local lock_dir="$1"
    local timeout="${2:-10}"
    local waited=0
    mkdir -p "$(dirname "$lock_dir")"

    while ! mkdir "$lock_dir" 2>/dev/null; do
        if [ -f "$lock_dir/pid" ]; then
            local owner
            owner=$(cat "$lock_dir/pid" 2>/dev/null || true)
            if [ -n "$owner" ] && ! kill -0 "$owner" 2>/dev/null; then
                rm -rf "$lock_dir"
                continue
            fi
        fi

        if [ "$waited" -ge "$timeout" ]; then
            err "Timed out waiting for lock: $lock_dir"
            return 1
        fi
        sleep 1
        waited=$((waited + 1))
    done

    echo "$$" > "$lock_dir/pid"
    return 0
}

_sentinel_release_lock() {
    local lock_dir="$1"
    if [ -f "$lock_dir/pid" ] && [ "$(cat "$lock_dir/pid" 2>/dev/null)" = "$$" ]; then
        rm -rf "$lock_dir"
    fi
}

daemon_health_check() {
    curl -sf -m "${SENTINEL_HEALTH_TIMEOUT:-2}" \
        "http://127.0.0.1:$SENTINEL_PORT/health" >/dev/null 2>&1
}

_sentinel_is_daemon_pid() {
    local pid="$1"
    local cmdline
    cmdline=$(ps -p "$pid" -o command= 2>/dev/null || true)
    case "$cmdline" in
        *daemon.py*) return 0 ;;
        *) return 1 ;;
    esac
}

_start_daemon_unlocked() {
    if [ -f "$DAEMON_PID_FILE" ] && kill -0 "$(cat "$DAEMON_PID_FILE")" 2>/dev/null; then
        local pid
        pid=$(cat "$DAEMON_PID_FILE")
        # Foot-gun guard: never kill a PID that isn't actually our daemon.
        if _sentinel_is_daemon_pid "$pid"; then
            # Process alive != daemon healthy. Probe before short-circuiting.
            if daemon_health_check; then
                log "Daemon already running (PID $pid)"
                return 0
            fi
            warn "Daemon PID $pid alive but /health unresponsive — restarting"
            kill -TERM "$pid" 2>/dev/null
            local k=0
            while [ $k -lt 20 ] && kill -0 "$pid" 2>/dev/null; do
                sleep 0.1
                k=$((k + 1))
            done
            kill -0 "$pid" 2>/dev/null && kill -KILL "$pid" 2>/dev/null
        else
            warn "PID file points to PID $pid but it is not daemon.py — clearing stale file"
        fi
        rm -f "$DAEMON_PID_FILE"
    fi

    mkdir -p "$STATE_DIR"

    log "Starting Sentinel daemon on 127.0.0.1:$SENTINEL_PORT..."
    cd "$SENTINEL_HOME"
    # Append (don't truncate) the daemon log — preserves crash context across
    # restarts. Marker line makes it easy to find the boundary between runs.
    echo "===== daemon starting at $(date -u +%FT%TZ) =====" >> "$DAEMON_LOG"
    SENTINEL_HARNESS="$SENTINEL_HARNESS" \
    SENTINEL_STATE_DIR="$STATE_DIR" \
    SENTINEL_HOME_DIR="$SENTINEL_HOME" \
    SENTINEL_PORT="$SENTINEL_PORT" \
    BRAINTRUST_API_KEY="${BRAINTRUST_API_KEY:-}" \
    AUTORESEARCH_ENABLED="${AUTORESEARCH_ENABLED:-true}" \
    FORGESTREAM_BRIDGE_ENABLED="${FORGESTREAM_BRIDGE_ENABLED:-true}" \
    python3 daemon.py >> "$DAEMON_LOG" 2>&1 &
    local daemon_pid=$!

    # Wait for daemon to be ready (max 5s)
    local attempts=0
    while [ $attempts -lt 50 ]; do
        if daemon_health_check; then
            log "Daemon ready (PID $daemon_pid)"
            local token_file="$STATE_DIR/daemon-token"
            if [ -f "$token_file" ]; then
                SENTINEL_TOKEN=$(cat "$token_file")
                export SENTINEL_TOKEN
                log "Auth token loaded"
            else
                warn "No daemon-token file found — auth disabled"
            fi
            return 0
        fi
        sleep 0.1
        attempts=$((attempts + 1))
    done

    err "Daemon failed to start. Check $DAEMON_LOG"
    return 1
}

start_daemon() {
    local lock_dir="$STATE_DIR/locks/daemon-${SENTINEL_PORT}.lock"
    local rc=0

    _sentinel_acquire_lock "$lock_dir" "${SENTINEL_DAEMON_LOCK_TIMEOUT:-15}" || return 1
    _start_daemon_unlocked || rc=$?
    _sentinel_release_lock "$lock_dir"
    return "$rc"
}
