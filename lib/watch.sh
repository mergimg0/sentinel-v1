# --- Watch/Unwatch: Per-Project Hook Management ---

# Defensive env sourcing — idempotent. Ensures STATE_DIR / SENTINEL_PORT
# are set even if this file is sourced from a context that didn't pre-source.
# shellcheck source=env.sh
source "$(dirname "${BASH_SOURCE[0]}")/env.sh"

if ! declare -F start_daemon >/dev/null 2>&1; then
    # shellcheck source=daemon.sh
    source "$(dirname "${BASH_SOURCE[0]}")/daemon.sh"
fi

# --- Daemon IPC: notify running daemon of watch/unwatch ---

_daemon_ipc() {
    # Usage: _daemon_ipc <endpoint> <project_path>
    # Endpoints: "watch" or "unwatch"
    local endpoint="$1"
    local project_path="$2"
    local token_file="$STATE_DIR/daemon-token"
    local token=""

    if [ -f "$token_file" ]; then
        token=$(cat "$token_file")
    fi

    local payload
    payload=$(python3 - "$project_path" <<'PYEOF'
import json, sys
print(json.dumps({"project_path": sys.argv[1]}))
PYEOF
)

    local response
    response=$(curl -sf -X POST "http://127.0.0.1:$SENTINEL_PORT/$endpoint" \
        -H "Authorization: Bearer $token" \
        -H "Content-Type: application/json" \
        -d "$payload" 2>/dev/null)

    if [ $? -eq 0 ] && [ -n "$response" ]; then
        log "Daemon notified: $endpoint $project_path"
        return 0
    fi

    if [ "${SENTINEL_REFRESHING_HOOKS:-}" = "1" ]; then
        warn "Daemon IPC failed for /$endpoint during hook refresh — not restarting daemon"
        return 1
    fi

    # Retry: restart daemon, re-read token, try once more
    warn "Daemon IPC failed for /$endpoint — restarting daemon..."
    start_daemon
    if [ -f "$token_file" ]; then
        token=$(cat "$token_file")
    fi

    response=$(curl -sf -X POST "http://127.0.0.1:$SENTINEL_PORT/$endpoint" \
        -H "Authorization: Bearer $token" \
        -H "Content-Type: application/json" \
        -d "$payload" 2>/dev/null)

    if [ $? -eq 0 ] && [ -n "$response" ]; then
        log "Daemon notified on retry: $endpoint $project_path"
        return 0
    fi

    err "Failed to notify daemon after retry. Project ${endpoint}ed on disk but daemon may need restart."
    return 1
}

SENTINEL_HOOKS_JSON='{
  "UserPromptSubmit": [
    {
      "hooks": [
        {
          "type": "http",
          "url": "http://127.0.0.1:SENTINEL_PORT_PLACEHOLDER/hook/user_prompt?_token=SENTINEL_TOKEN_PLACEHOLDER&sentinel=1&sentinel_harness=SENTINEL_HARNESS_PLACEHOLDER&sentinel_port=SENTINEL_PORT_PLACEHOLDER&sentinel_version=1",
          "timeout": 5
        }
      ]
    }
  ],
  "PreToolUse": [
    {
      "matcher": "Task|Agent",
      "hooks": [
        {
          "type": "http",
          "url": "http://127.0.0.1:SENTINEL_PORT_PLACEHOLDER/hook/pre_tool?_token=SENTINEL_TOKEN_PLACEHOLDER&sentinel=1&sentinel_harness=SENTINEL_HARNESS_PLACEHOLDER&sentinel_port=SENTINEL_PORT_PLACEHOLDER&sentinel_version=1",
          "timeout": 10
        }
      ]
    }
  ],
  "PostToolUse": [
    {
      "matcher": "*",
      "hooks": [
        {
          "type": "http",
          "url": "http://127.0.0.1:SENTINEL_PORT_PLACEHOLDER/hook/post_tool?_token=SENTINEL_TOKEN_PLACEHOLDER&sentinel=1&sentinel_harness=SENTINEL_HARNESS_PLACEHOLDER&sentinel_port=SENTINEL_PORT_PLACEHOLDER&sentinel_version=1",
          "timeout": 3
        }
      ]
    }
  ],
  "Stop": [
    {
      "hooks": [
        {
          "type": "http",
          "url": "http://127.0.0.1:SENTINEL_PORT_PLACEHOLDER/hook/stop?_token=SENTINEL_TOKEN_PLACEHOLDER&sentinel=1&sentinel_harness=SENTINEL_HARNESS_PLACEHOLDER&sentinel_port=SENTINEL_PORT_PLACEHOLDER&sentinel_version=1",
          "timeout": 5
        }
      ]
    }
  ]
}'

watch_project() {
    local project_dir="$1"
    local force_flag="${2:-}"

    if [ ! -d "$project_dir" ]; then
        err "Directory not found: $project_dir"
        return 1
    fi

    # Fix 4: Validate watch target — must be a git repo or use --force
    project_dir="$(cd "$project_dir" && pwd)"
    if [ ! -d "$project_dir/.git" ] && [ "$force_flag" != "--force" ]; then
        err "$project_dir is not a git repository."
        err "Watching non-repo directories (especially ~) causes cross-project hook bleeding."
        err "Use './start.sh watch $project_dir --force' to override."
        return 1
    fi

    if [ "${SENTINEL_REFRESHING_HOOKS:-}" != "1" ]; then
        # Ensure daemon is running before registration (generates auth token).
        start_daemon
    fi

    _sentinel_materialize_project_hooks "$project_dir" || return $?

    if [ "${SENTINEL_REFRESHING_HOOKS:-}" = "1" ]; then
        log "Refreshed hooks without daemon restart: $project_dir"
        return 0
    fi

    # Notify daemon via IPC — register project in memory
    _daemon_ipc "watch" "$project_dir"
}

_sentinel_materialize_project_hooks() {
    local project_dir="$1"

    local claude_dir="$project_dir/.claude"
    local settings_file="$claude_dir/settings.json"
    local registry_lock="$STATE_DIR/locks/watch-registry.lock"
    local rc=0

    mkdir -p "$claude_dir"
    _sentinel_acquire_lock "$registry_lock" "${SENTINEL_REGISTRY_LOCK_TIMEOUT:-15}" || return 1

    # Export hooks JSON with port + auth token substituted for Python subprocess
    local token=""
    local token_file="$STATE_DIR/daemon-token"
    if [ -f "$token_file" ]; then
        token=$(cat "$token_file")
    fi
    if [ -z "$token" ] && [ "${SENTINEL_REFRESHING_HOOKS:-}" = "1" ]; then
        err "Cannot refresh hooks without existing daemon-token: $token_file"
        _sentinel_release_lock "$registry_lock"
        return 1
    fi
    local materialized_hooks_json
    materialized_hooks_json=$(printf '%s' "$SENTINEL_HOOKS_JSON" \
        | sed "s/SENTINEL_PORT_PLACEHOLDER/$SENTINEL_PORT/g" \
        | sed "s/SENTINEL_TOKEN_PLACEHOLDER/$token/g" \
        | sed "s/SENTINEL_HARNESS_PLACEHOLDER/$SENTINEL_HARNESS/g")
    export SENTINEL_HOOKS_JSON_MATERIALIZED="$materialized_hooks_json"

    # Fix 1 & 2: Use sys.argv (no injection) + atomic write (no truncation risk)
    # Fix 7: Strip ALL existing sentinel hooks before adding new ones.
    # Previous logic appended by URL dedup, but token rotation makes URLs
    # different each time, causing unbounded hook accumulation (6+ copies).
    python3 - "$settings_file" "$SENTINEL_PORT" "$SENTINEL_HARNESS" <<'PYEOF' || rc=$?
import json, sys, os, tempfile
from urllib.parse import parse_qs, urlparse

settings_file = sys.argv[1]
port = sys.argv[2]
harness = sys.argv[3]
current_port = int(port)

# Read hooks template from stdin-adjacent env
hooks_json = os.environ.get("SENTINEL_HOOKS_JSON_MATERIALIZED", "")
if not hooks_json:
    print("ERROR: No hooks JSON provided", file=sys.stderr)
    sys.exit(1)

sentinel = json.loads(hooks_json)

if os.path.exists(settings_file):
    existing = json.load(open(settings_file))
else:
    existing = {}
created_new = not os.path.exists(settings_file)

if "hooks" not in existing:
    existing["hooks"] = {}

# Sentinel hook URL path patterns. Ownership is encoded in query params rather
# than extra JSON keys so the existing Claude settings schema stays unchanged.
SENTINEL_PATHS = {"/hook/user_prompt", "/hook/pre_tool", "/hook/post_tool", "/hook/stop"}
SENTINEL_LOCAL_HOSTS = {"127.0.0.1", "localhost"}
SENTINEL_MARKER_VERSION = "1"
MARKER_KEYS = ("sentinel", "sentinel_harness", "sentinel_port", "sentinel_version")
EXPECTED_LEGACY = {
    "UserPromptSubmit": {"path": "/hook/user_prompt", "timeout": 5, "matcher": None},
    "PreToolUse": {"path": "/hook/pre_tool", "timeout": 10, "matcher": "Task|Agent"},
    "PostToolUse": {"path": "/hook/post_tool", "timeout": 3, "matcher": "*"},
    "Stop": {"path": "/hook/stop", "timeout": 5, "matcher": None},
}

def first_query_value(params, key):
    values = params.get(key)
    if not values or len(values) != 1:
        return None
    return values[0]

def sentinel_url_info(url):
    try:
        parsed = urlparse(url)
        parsed_port = parsed.port
    except ValueError:
        return None
    if parsed.scheme != "http":
        return None
    if parsed.hostname not in SENTINEL_LOCAL_HOSTS:
        return None
    if parsed.path not in SENTINEL_PATHS:
        return None
    if parsed_port is None:
        return None
    return {
        "path": parsed.path,
        "port": parsed_port,
        "params": parse_qs(parsed.query, keep_blank_values=True),
    }

def marker_from_params(params):
    if not any(key in params for key in MARKER_KEYS):
        return None, None
    values = {key: first_query_value(params, key) for key in MARKER_KEYS}
    if None in values.values():
        return None, "malformed Sentinel ownership marker"
    try:
        marker_port = int(values["sentinel_port"])
    except ValueError:
        return None, "malformed Sentinel ownership marker"
    if values["sentinel"] != "1":
        return None, "malformed Sentinel ownership marker"
    if values["sentinel_harness"] not in {"claude", "codex"}:
        return None, "malformed Sentinel ownership marker"
    if values["sentinel_version"] != SENTINEL_MARKER_VERSION:
        return None, "unsupported Sentinel ownership marker version"
    return {
        "harness": values["sentinel_harness"],
        "port": marker_port,
        "version": values["sentinel_version"],
    }, None

def exact_legacy_sentinel_entry(event_type, entry, sentinel_hook_infos):
    """Compatibility rule:
    - exact unmarked Sentinel hooks on this port are migrated to marked hooks;
    - exact unmarked Sentinel hooks on another port are preserved.
    Ambiguous Sentinel-looking entries are not rewritten silently.
    """
    expected = EXPECTED_LEGACY.get(event_type)
    if expected is None:
        return False
    if set(entry.keys()) - {"matcher", "hooks"}:
        return False
    expected_matcher = expected["matcher"]
    if expected_matcher is None:
        if "matcher" in entry:
            return False
    elif entry.get("matcher") != expected_matcher:
        return False
    hooks = entry.get("hooks")
    if not isinstance(hooks, list) or len(hooks) != 1:
        return False
    hook = hooks[0]
    if not isinstance(hook, dict):
        return False
    if set(hook.keys()) - {"type", "url", "timeout"}:
        return False
    if hook.get("type") != "http" or hook.get("timeout") != expected["timeout"]:
        return False
    info = sentinel_hook_infos[0][1]
    if info["path"] != expected["path"]:
        return False
    if any(key not in {"_token"} for key in info["params"]):
        return False
    return True

def classify_entry(event_type, entry):
    hooks = entry.get("hooks", []) if isinstance(entry, dict) else []
    if not isinstance(hooks, list):
        return "preserve", None

    sentinel_hook_infos = []
    non_sentinel_hook_count = 0
    for hook in hooks:
        if not isinstance(hook, dict):
            non_sentinel_hook_count += 1
            continue
        info = sentinel_url_info(hook.get("url", ""))
        if info is None:
            non_sentinel_hook_count += 1
        else:
            sentinel_hook_infos.append((hook, info))

    if not sentinel_hook_infos:
        return "preserve", None
    if non_sentinel_hook_count:
        return "conflict", "mixed Sentinel and non-Sentinel hooks in one entry"

    markers = []
    legacy_infos = []
    for _hook, info in sentinel_hook_infos:
        marker, marker_error = marker_from_params(info["params"])
        if marker_error:
            return "conflict", marker_error
        if marker is None:
            legacy_infos.append(info)
        else:
            markers.append(marker)

    if markers and legacy_infos:
        return "conflict", "mixed marked and legacy Sentinel hooks in one entry"

    if markers:
        marker_owners = {(m["harness"], m["port"], m["version"]) for m in markers}
        if len(marker_owners) != 1:
            return "conflict", "mixed Sentinel ownership markers in one entry"
        marker_harness, _marker_port, _marker_version = next(iter(marker_owners))
        if marker_harness == harness:
            return "replace", None
        return "preserve", None

    if not exact_legacy_sentinel_entry(event_type, entry, sentinel_hook_infos):
        return "conflict", "unmarked Sentinel-looking hook is not an exact legacy Sentinel hook"

    legacy_ports = {info["port"] for info in legacy_infos}
    if legacy_ports == {current_port}:
        return "replace", None
    return "preserve", None

conflicts = []
for event_type, entries in list(existing["hooks"].items()):
    kept_entries = []
    for entry in entries:
        action, reason = classify_entry(event_type, entry)
        if action == "replace":
            continue
        if action == "conflict":
            conflicts.append({"event": event_type, "reason": reason})
            kept_entries.append(entry)
            continue
        kept_entries.append(entry)
    if kept_entries:
        existing["hooks"][event_type] = kept_entries
    else:
        del existing["hooks"][event_type]

if conflicts:
    print(
        "ERROR: Existing hook entries are not safely Sentinel-owned. "
        f"Current harness={harness} port={current_port}; conflicts={conflicts}.",
        file=sys.stderr,
    )
    sys.exit(73)

# Now add the fresh sentinel hooks with current token
for event_type, hook_entries in sentinel.items():
    if event_type not in existing["hooks"]:
        existing["hooks"][event_type] = []
    existing["hooks"][event_type].extend(hook_entries)

# Atomic write: tmp file then rename
dir_name = os.path.dirname(settings_file)
fd, tmp_path = tempfile.mkstemp(dir=dir_name, suffix=".tmp")
with os.fdopen(fd, "w") as f:
    json.dump(existing, f, indent=2)
os.rename(tmp_path, settings_file)

action = "Created new" if created_new else "Merged into existing"
print(f"{action} settings")
PYEOF
    if [ "$rc" -ne 0 ]; then
        _sentinel_release_lock "$registry_lock"
        return "$rc"
    fi

    # Store watched port for reliable unwatch (Fix 3)
    echo "$SENTINEL_PORT" > "$claude_dir/.sentinel-port"

    # Register project in the registry for daemon routing
    local registry_file="$STATE_DIR/registry.json"
    python3 - "$registry_file" "$project_dir" "$SENTINEL_PORT" "$SENTINEL_HARNESS" <<'PYEOF' || rc=$?
import json, sys, os, tempfile
from datetime import datetime, timezone

registry_file = sys.argv[1]
project_dir = sys.argv[2]
port = int(sys.argv[3])
harness = sys.argv[4]

registry = {}
if os.path.exists(registry_file):
    registry = json.load(open(registry_file))

registry[project_dir] = {
    "port": port,
    "harness": harness,
    "watched_at": datetime.now(timezone.utc).isoformat(),
}

os.makedirs(os.path.dirname(registry_file), exist_ok=True)
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(registry_file), suffix=".tmp")
with os.fdopen(fd, "w") as f:
    json.dump(registry, f, indent=2)
os.rename(tmp, registry_file)
print(f"Registered in sentinel registry")
PYEOF
    if [ "$rc" -ne 0 ]; then
        _sentinel_release_lock "$registry_lock"
        return "$rc"
    fi

    # Create per-project state directory
    local project_hash
    project_hash=$(python3 - "$project_dir" <<'PYEOF'
import hashlib
import sys
from pathlib import Path

p = sys.argv[1]
h = hashlib.md5(p.encode()).hexdigest()[:6]
print(f"{Path(p).name}-{h}")
PYEOF
)
    local project_state="$STATE_DIR/projects/$project_hash"
    mkdir -p "$project_state/modes"/{prompt_forge,orange_team,insight_miner,coach}
    mkdir -p "$project_state/grpo"

    log "Watching: $project_dir"
    log "Project ID: $project_hash"
    log "State dir: $project_state"
    log "Hooks: $settings_file"
    log "Port: $SENTINEL_PORT"

    _sentinel_release_lock "$registry_lock"
    return 0
}

refresh_registered_project_hooks() {
    local registry_file="$STATE_DIR/registry.json"
    local refresh_lock="$STATE_DIR/locks/registry-refresh.lock"
    local project_count=0
    local skipped_count=0
    local max_projects="${SENTINEL_MAX_REFRESH_PROJECTS:-64}"
    local rc=0

    if [ ! -f "$registry_file" ]; then
        log "No registry found at $registry_file"
        return 0
    fi

    _sentinel_acquire_lock "$refresh_lock" "${SENTINEL_REFRESH_LOCK_TIMEOUT:-15}" || return 1
    while IFS= read -r -d '' registered_project; do
        if [ "$project_count" -ge "$max_projects" ]; then
            err "Registry refresh exceeded SENTINEL_MAX_REFRESH_PROJECTS=$max_projects"
            rc=1
            break
        fi
        if [ -d "$registered_project" ]; then
            SENTINEL_REFRESHING_HOOKS=1 _sentinel_materialize_project_hooks "$registered_project" || rc=$?
            if [ "$rc" -ne 0 ]; then
                break
            fi
            project_count=$((project_count + 1))
        else
            skipped_count=$((skipped_count + 1))
        fi
    done < <(python3 - "$registry_file" <<'PYEOF'
import json, sys
from pathlib import Path

registry_file = Path(sys.argv[1])
try:
    registry = json.loads(registry_file.read_text())
except Exception:
    registry = {}

for path, meta in registry.items():
    if isinstance(meta, dict) and meta.get("is_mode"):
        continue
    sys.stdout.buffer.write(path.encode("utf-8") + b"\0")
PYEOF
)

    _sentinel_release_lock "$refresh_lock"
    if [ "$rc" -ne 0 ]; then
        return "$rc"
    fi
    log "Refreshed hook tokens for $project_count projects ($skipped_count skipped)"
}

watch_mode() {
    # Watch a mode terminal directory for self-observation
    # Creates minimal .claude/settings.json with sentinel hooks
    local mode_dir="$1"
    local mode_name
    mode_name=$(basename "$mode_dir")

    if [ ! -d "$mode_dir" ]; then
        return 0
    fi

    local claude_dir="$mode_dir/.claude"
    local settings_file="$claude_dir/settings.json"
    mkdir -p "$claude_dir"

    # Read current token
    local token=""
    local token_file="$STATE_DIR/daemon-token"
    if [ -f "$token_file" ]; then
        token=$(cat "$token_file")
    fi

    # Create minimal settings with sentinel hooks
    python3 - "$settings_file" "$SENTINEL_PORT" "$token" <<'PYEOF'
import json, sys, os, tempfile

settings_file = sys.argv[1]
port = sys.argv[2]
token = sys.argv[3]

hooks = {
    "UserPromptSubmit": [{"hooks": [{"type": "http", "url": f"http://127.0.0.1:{port}/hook/user_prompt?_token={token}", "timeout": 5}]}],
    "PostToolUse": [{"matcher": "*", "hooks": [{"type": "http", "url": f"http://127.0.0.1:{port}/hook/post_tool?_token={token}", "timeout": 3}]}],
    "Stop": [{"hooks": [{"type": "http", "url": f"http://127.0.0.1:{port}/hook/stop?_token={token}", "timeout": 5}]}],
}

if os.path.exists(settings_file):
    existing = json.load(open(settings_file))
else:
    existing = {}

existing["hooks"] = hooks

os.makedirs(os.path.dirname(settings_file), exist_ok=True)
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(settings_file), suffix=".tmp")
with os.fdopen(fd, "w") as f:
    json.dump(existing, f, indent=2)
os.rename(tmp, settings_file)
PYEOF

    # Register mode directory in the daemon registry
    local registry_file="$STATE_DIR/registry.json"
    python3 - "$registry_file" "$mode_dir" "$SENTINEL_PORT" <<'PYEOF'
import json, sys, os, tempfile
from datetime import datetime, timezone

registry_file = sys.argv[1]
mode_dir = sys.argv[2]
port = int(sys.argv[3])

registry = {}
if os.path.exists(registry_file):
    registry = json.load(open(registry_file))

registry[mode_dir] = {
    "port": port,
    "watched_at": datetime.now(timezone.utc).isoformat(),
    "is_mode": True,
}

os.makedirs(os.path.dirname(registry_file), exist_ok=True)
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(registry_file), suffix=".tmp")
with os.fdopen(fd, "w") as f:
    json.dump(registry, f, indent=2)
os.rename(tmp, registry_file)
PYEOF

    log "Self-observation: watching mode $mode_name"
}

watch_all_modes() {
    # Wire self-observation for all mode terminals
    for mode_dir in "$SENTINEL_HOME"/modes/*/; do
        watch_mode "$mode_dir"
    done
    log "Self-observation wired for all modes"
}

unwatch_project() {
    local project_dir="$1"

    if [ ! -d "$project_dir" ]; then
        err "Directory not found: $project_dir"
        return 1
    fi

    project_dir="$(cd "$project_dir" && pwd)"
    local settings_file="$project_dir/.claude/settings.json"
    local port_file="$project_dir/.claude/.sentinel-port"

    if [ ! -f "$settings_file" ]; then
        warn "No .claude/settings.json found in $project_dir"
        return 0
    fi

    # Fix 3: Match by URL path pattern, not port number
    # Also try stored port for belt-and-suspenders
    python3 - "$settings_file" "$SENTINEL_PORT" "$SENTINEL_HARNESS" <<'PYEOF'
import json, sys, os, tempfile
from urllib.parse import parse_qs, urlparse

settings_file = sys.argv[1]
current_port = int(sys.argv[2])
harness = sys.argv[3]

settings = json.load(open(settings_file))
if "hooks" not in settings:
    print("No hooks found")
    sys.exit(0)

# Match only Sentinel hooks owned by this harness. Other-harness and
# other-port legacy hooks are preserved so Claude/Codex can share a project.
SENTINEL_PATHS = {"/hook/user_prompt", "/hook/pre_tool", "/hook/post_tool", "/hook/stop"}
SENTINEL_LOCAL_HOSTS = {"127.0.0.1", "localhost"}
MARKER_KEYS = ("sentinel", "sentinel_harness", "sentinel_port", "sentinel_version")

def first_query_value(params, key):
    values = params.get(key)
    if not values or len(values) != 1:
        return None
    return values[0]

def sentinel_url_info(url):
    try:
        parsed = urlparse(url)
        parsed_port = parsed.port
    except ValueError:
        return None
    if parsed.scheme != "http":
        return None
    if parsed.hostname not in SENTINEL_LOCAL_HOSTS:
        return None
    if parsed.path not in SENTINEL_PATHS:
        return None
    if parsed_port is None:
        return None
    return {
        "port": parsed_port,
        "params": parse_qs(parsed.query, keep_blank_values=True),
    }

def marker_from_params(params):
    if not any(key in params for key in MARKER_KEYS):
        return None
    values = {key: first_query_value(params, key) for key in MARKER_KEYS}
    if None in values.values() or values["sentinel"] != "1":
        return None
    if values["sentinel_harness"] not in {"claude", "codex"}:
        return None
    try:
        marker_port = int(values["sentinel_port"])
    except ValueError:
        return None
    return {"harness": values["sentinel_harness"], "port": marker_port}

def remove_for_current_harness(entry):
    hooks = entry.get("hooks", []) if isinstance(entry, dict) else []
    if not isinstance(hooks, list):
        return False

    sentinel_infos = []
    non_sentinel_count = 0
    for hook in hooks:
        if not isinstance(hook, dict):
            non_sentinel_count += 1
            continue
        info = sentinel_url_info(hook.get("url", ""))
        if info is None:
            non_sentinel_count += 1
        else:
            sentinel_infos.append(info)

    if not sentinel_infos or non_sentinel_count:
        return False

    markers = [marker_from_params(info["params"]) for info in sentinel_infos]
    if all(marker is not None for marker in markers):
        return all(marker["harness"] == harness for marker in markers)

    if any(marker is not None for marker in markers):
        return False

    # Legacy unmarked Sentinel entries are removable only for this port.
    return {info["port"] for info in sentinel_infos} == {current_port}

for event_type in list(settings["hooks"].keys()):
    entries = settings["hooks"][event_type]
    cleaned = []
    for entry in entries:
        if not remove_for_current_harness(entry):
            cleaned.append(entry)
    if cleaned:
        settings["hooks"][event_type] = cleaned
    else:
        del settings["hooks"][event_type]

if not settings.get("hooks"):
    settings.pop("hooks", None)

# Atomic write
dir_name = os.path.dirname(settings_file)
fd, tmp_path = tempfile.mkstemp(dir=dir_name, suffix=".tmp")
with os.fdopen(fd, "w") as f:
    json.dump(settings, f, indent=2)
os.rename(tmp_path, settings_file)
print("Sentinel hooks removed")
PYEOF

    rm -f "$port_file"

    # Remove from registry
    local registry_file="$STATE_DIR/registry.json"
    if [ -f "$registry_file" ]; then
        python3 - "$registry_file" "$project_dir" <<'PYEOF'
import json, sys, os, tempfile

registry_file = sys.argv[1]
project_dir = sys.argv[2]

registry = json.load(open(registry_file))
registry.pop(project_dir, None)

fd, tmp = tempfile.mkstemp(dir=os.path.dirname(registry_file), suffix=".tmp")
with os.fdopen(fd, "w") as f:
    json.dump(registry, f, indent=2)
os.rename(tmp, registry_file)
PYEOF
    fi

    # Notify daemon if running — best-effort, don't restart just for unwatch
    if [ -f "$DAEMON_PID_FILE" ] && kill -0 "$(cat "$DAEMON_PID_FILE")" 2>/dev/null; then
        local token=""
        local token_file="$STATE_DIR/daemon-token"
        if [ -f "$token_file" ]; then
            token=$(cat "$token_file")
        fi
        curl -sf -X POST "http://127.0.0.1:$SENTINEL_PORT/unwatch" \
            -H "Authorization: Bearer $token" \
            -H "Content-Type: application/json" \
            -d "{\"project_path\": \"$project_dir\"}" >/dev/null 2>&1 && {
            log "Daemon notified: project unregistered"
        } || {
            warn "Could not notify daemon — it will sync on next restart"
        }
    fi

    log "Unwatched: $project_dir"
}
