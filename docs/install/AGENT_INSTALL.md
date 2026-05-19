# Sentinel Agent Installation Protocol

This file is written for an installing LLM agent. It is intentionally granular.
Follow it as a protocol, not as inspiration.

Sentinel is a provider-neutral daemon with harness adapters. Claude, Codex,
Gemini, local model shells, and future tools are not Sentinel itself. They are
event sources that need an adapter.

## Machine-Readable Contract

```yaml
document_id: sentinel-agent-install-protocol
version: 1
canonical_home_default: "~/.sentinel"
state_root_default: "~/.sentinel/state"
venv_default: "~/.sentinel/.venv"
install_style: "idempotent, non-destructive, verify-after-each-step"
documentation_scope: "installation guidance only"
supported_harnesses:
  codex:
    state_dir_default: "~/.sentinel/state/codex"
    port_default: 9101
    hook_surface: "Codex command hooks"
    hook_config_candidates:
      - "~/.codex/hooks.json"
      - "~/.codex/config.toml"
    bridge_script: "codex_hook_bridge.py"
  claude:
    state_dir_default: "~/.sentinel/state/claude"
    port_default: 9100
    hook_surface: "Claude Code HTTP hooks"
    hook_config_candidates:
      - "<project>/.claude/settings.json"
    bridge_script: "direct HTTP hook to /hook/*"
forbidden_paths:
  - "checker/"
forbidden_archive_branches:
  - "archive-checker-main"
  - "archive-checker-sprint-12"
forbidden_components:
  - "divergence_detector"
  - "adversarial_verifier"
  - "pytest_replay_verifier"
  - "bugsinpy_env"
required_completion_report: true
unknown_harness_policy: "stop after discovery and write an adapter plan"
```

## 1. Mission

Install Sentinel on a machine where an operator uses one or more LLM coding
harnesses. The installer must:

1. Put Sentinel core in a model-neutral home, defaulting to `~/.sentinel`.
2. Configure one harness adapter at a time.
3. Keep each harness state isolated.
4. Wire hooks without clobbering existing user or tool configuration.
5. Prove the daemon, hook bridge, project routing, and event consumption work.
6. Report exact installed paths, ports, files changed, and validation results.

The installer must not treat a provider-specific directory name as the identity
of Sentinel. A path like `~/.claude/sentinel` is legacy compatibility, not the
canonical design.

## 2. Non-Negotiable Safety Rules

Before doing anything, read these rules aloud in your own plan and follow them.

1. Do not read, restore, merge, cherry-pick, or copy from the archived
   `checker/` branches unless the user explicitly instructs you to do so.
2. Do not create or re-add a `checker/` path on `main`.
3. Do not use `divergence_detector`, `adversarial_verifier`,
   `pytest_replay_verifier`, `bugsinpy_env`, or related archived checker
   components as templates.
4. Do not hardcode `~/.claude/sentinel` in new installation commands.
5. Do not assume the harness is Codex just because the current agent is Codex.
6. Do not assume the harness is Claude just because some files or old docs say
   `.claude`.
7. Do not overwrite any hook file wholesale. Parse, merge, and atomically write.
8. Always back up hook/config files before editing them.
9. Do not watch `$HOME`, `/`, or a broad parent directory unless the operator
   explicitly approves a forced broad watch.
10. Do not keep going after a validation failure. Diagnose and fix the failed
    step first.
11. Do not mark installation complete until a synthetic hook event and a real
    harness-session event have both reached Sentinel.
12. Do not invent a Loop Worker mission. It needs an explicit user-provided
    mission contract.

## 3. Terms

Use these terms consistently.

- `Sentinel core`: the repository containing `daemon.py`, `start.sh`,
  `codex_hook_bridge.py`, `lib/`, `modes/`, and tests.
- `Sentinel home`: the directory containing Sentinel core. Canonical default:
  `~/.sentinel`.
- `Harness`: the coding tool or shell that emits session events, such as
  Codex or Claude Code.
- `Harness adapter`: the hook wiring, bridge, state root, launcher, and event
  mapping for one harness.
- `State root`: per-harness daemon state. Canonical shape:
  `~/.sentinel/state/<harness>`.
- `Project registration`: Sentinel's routing table entry for one project path.
- `Mode terminal`: a Sentinel analysis session such as `orange_team`,
  `arch_sentinel`, or `loop_worker`.
- `Observation`: hook events reach Sentinel.
- `Intervention`: Sentinel injects guidance back into a working session.
  Codex bridge v0 may be observation-only depending on current implementation.

## 4. Required Installation Variables

Set these variables explicitly. Do not rely on provider-shaped defaults.

```bash
export SENTINEL_HOME="${SENTINEL_HOME:-$HOME/.sentinel}"
export SENTINEL_STATE_ROOT="${SENTINEL_STATE_ROOT:-$HOME/.sentinel/state}"
: "${SENTINEL_HARNESS:?Set SENTINEL_HARNESS to codex or claude before running this protocol}"
export SENTINEL_HARNESS

case "$SENTINEL_HARNESS" in
  codex)
    export SENTINEL_STATE_DIR="${SENTINEL_STATE_DIR:-$SENTINEL_STATE_ROOT/codex}"
    export SENTINEL_PORT="${SENTINEL_PORT:-9101}"
    ;;
  claude)
    export SENTINEL_STATE_DIR="${SENTINEL_STATE_DIR:-$SENTINEL_STATE_ROOT/claude}"
    export SENTINEL_PORT="${SENTINEL_PORT:-9100}"
    ;;
  *)
    echo "Unknown SENTINEL_HARNESS=$SENTINEL_HARNESS"
    echo "Stop and write an adapter plan before installing hooks."
    exit 64
    ;;
esac

export SENTINEL_HOME_DIR="$SENTINEL_HOME"
export PATH="$SENTINEL_HOME/.venv/bin:$PATH"
```

Why this matters:

- `SENTINEL_HOME_DIR` tells current Sentinel scripts where the code lives.
- `SENTINEL_STATE_DIR` prevents Claude and Codex state collision.
- `SENTINEL_PORT` lets two harness daemons run side by side.
- `PATH="$SENTINEL_HOME/.venv/bin:$PATH"` makes scripts that call `python3`
  use the Sentinel virtual environment.

## 5. Phase 0: Scope Discovery

Run discovery before changing files.

```bash
set -u
date
uname -a
id
printf 'SHELL=%s\n' "${SHELL:-unknown}"
printf 'HOME=%s\n' "$HOME"
printf 'PWD=%s\n' "$PWD"
command -v git || true
command -v python3 || true
command -v codex || true
command -v claude || true
```

Record these facts in your notes:

```text
OS:
Shell:
Python:
Git:
Codex installed: yes/no
Claude installed: yes/no
Requested harness:
Canonical Sentinel home:
```

If both `codex` and `claude` exist, do not configure both automatically. Ask or
select only the harness requested by the operator.

## 6. Phase 1: Locate Existing Sentinel Checkouts

Check for canonical and legacy locations.

```bash
for p in "$HOME/.sentinel" "$HOME/.claude/sentinel" "$HOME/.local/share/sentinel"; do
  if [ -e "$p" ]; then
    printf 'FOUND %s\n' "$p"
    if [ -d "$p/.git" ]; then
      git -C "$p" status --short --branch || true
      git -C "$p" remote -v || true
      git -C "$p" log --oneline -3 || true
    fi
  else
    printf 'MISSING %s\n' "$p"
  fi
done
```

Decision rules:

1. If `~/.sentinel` exists and is a Sentinel checkout, use it.
2. If only `~/.claude/sentinel` exists and the operator wants zero movement,
   you may use it by setting `SENTINEL_HOME_DIR="$HOME/.claude/sentinel"`.
3. If only `~/.claude/sentinel` exists and the operator approves canonical
   migration, clone or copy into `~/.sentinel` rather than keeping new install
   instructions tied to `.claude`.
4. If a checkout has uncommitted changes, do not move it or overwrite it.
5. If no checkout exists, clone into `~/.sentinel`.

## 7. Phase 2: Clone Or Update Sentinel Core

### 7.1 Fresh Clone

Use SSH if available and authenticated:

```bash
mkdir -p "$(dirname "$SENTINEL_HOME")"
git clone git@github.com:mergimg0/sentinel.git "$SENTINEL_HOME"
```

If SSH is unavailable, use HTTPS:

```bash
mkdir -p "$(dirname "$SENTINEL_HOME")"
git clone https://github.com/mergimg0/sentinel.git "$SENTINEL_HOME"
```

Verify:

```bash
test -d "$SENTINEL_HOME/.git"
test -f "$SENTINEL_HOME/start.sh"
test -f "$SENTINEL_HOME/daemon.py"
test -f "$SENTINEL_HOME/requirements.txt"
git -C "$SENTINEL_HOME" status --short --branch
```

### 7.2 Existing Checkout

Do not run `git reset --hard`. Do not discard user changes.

```bash
git -C "$SENTINEL_HOME" status --short --branch
git -C "$SENTINEL_HOME" remote -v
git -C "$SENTINEL_HOME" log --oneline -5
```

If the worktree is clean and the operator wants the latest main:

```bash
git -C "$SENTINEL_HOME" fetch origin main
git -C "$SENTINEL_HOME" merge --ff-only origin/main
```

If the worktree is dirty, stop and report:

```text
Sentinel checkout is dirty at <path>. I will not update it automatically.
Dirty files:
<git status --short output>
```

## 8. Phase 3: Python Environment

Sentinel currently uses Python scripts and shell launchers. Create a dedicated
virtual environment inside `SENTINEL_HOME`.

```bash
cd "$SENTINEL_HOME"
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Verify imports:

```bash
cd "$SENTINEL_HOME"
. .venv/bin/activate
python - <<'PY'
import fastapi
import uvicorn
import pydantic
import httpx
import aiohttp
print("python imports ok")
PY
```

Verify core files are importable enough to load config:

```bash
cd "$SENTINEL_HOME"
. .venv/bin/activate
SENTINEL_HOME_DIR="$SENTINEL_HOME" \
SENTINEL_STATE_DIR="$SENTINEL_STATE_DIR" \
SENTINEL_HARNESS="$SENTINEL_HARNESS" \
SENTINEL_PORT="$SENTINEL_PORT" \
python - <<'PY'
import config
print("HARNESS", config.HARNESS)
print("HOME", config.SENTINEL_HOME)
print("STATE", config.STATE_DIR)
print("PORT", config.DAEMON_PORT)
PY
```

Expected:

- `HARNESS` equals the requested harness.
- `HOME` equals `~/.sentinel` or the explicit operator-approved path.
- `STATE` equals `~/.sentinel/state/<harness>` unless explicitly overridden.
- `PORT` equals the harness port.

## 9. Phase 4: Harness Selection

Select exactly one harness per install pass.

```bash
case "$SENTINEL_HARNESS" in
  codex)
    command -v codex >/dev/null || {
      echo "Codex requested but codex command is not installed."
      exit 65
    }
    ;;
  claude)
    command -v claude >/dev/null || {
      echo "Claude requested but claude command is not installed."
      exit 65
    }
    ;;
esac
```

Adapter boundaries:

| Harness | Sentinel identity? | Default state dir | Default port | Hook type |
| --- | --- | --- | --- | --- |
| `codex` | no | `~/.sentinel/state/codex` | `9101` | command hook to bridge |
| `claude` | no | `~/.sentinel/state/claude` | `9100` | HTTP hook to daemon |
| future | no | `~/.sentinel/state/<name>` | assigned port | adapter-specific |

If the harness is not listed, stop. Create an adapter plan containing:

```text
Harness name:
How it emits hook events:
Where hook config lives:
Can hooks run commands, HTTP calls, or both:
Event names available:
Fields available per event:
How to run a non-blocking bridge:
How to start a mode terminal:
State dir:
Port:
Smoke test:
```

## 10. Phase 5: Start The Daemon

Start the daemon with explicit neutral home and isolated state.

```bash
mkdir -p "$SENTINEL_STATE_DIR"
cd "$SENTINEL_HOME"
. .venv/bin/activate

SENTINEL_HOME_DIR="$SENTINEL_HOME" \
SENTINEL_HARNESS="$SENTINEL_HARNESS" \
SENTINEL_STATE_DIR="$SENTINEL_STATE_DIR" \
SENTINEL_PORT="$SENTINEL_PORT" \
PATH="$SENTINEL_HOME/.venv/bin:$PATH" \
./start.sh daemon
```

Verify health:

```bash
curl -sf "http://127.0.0.1:$SENTINEL_PORT/health" | python3 -m json.tool
```

Verify token:

```bash
test -s "$SENTINEL_STATE_DIR/daemon-token"
printf 'token file: %s\n' "$SENTINEL_STATE_DIR/daemon-token"
```

Verify daemon process and log:

```bash
cat "$SENTINEL_STATE_DIR/daemon-$SENTINEL_PORT.pid"
tail -n 80 "$SENTINEL_STATE_DIR/daemon-$SENTINEL_PORT.log"
```

Do not continue unless `/health` returns JSON with a healthy status.

## 11. Phase 6: Register A Project

Pick the exact project to watch.

```bash
export PROJECT_PATH="/absolute/path/to/project"
test -d "$PROJECT_PATH"
```

Reject broad paths by default:

```bash
case "$PROJECT_PATH" in
  "$HOME"|"$HOME/"|"/"|"/Users"|"/Users/"|"/Users/$(id -un)"|"/Users/$(id -un)/"|"/home"|"/home/"|"/home/$(id -un)"|"/home/$(id -un)/")
    echo "Refusing broad watch target: $PROJECT_PATH"
    echo "Ask the operator for a specific project path."
    exit 66
    ;;
esac
```

Register the project in Sentinel's neutral registry. This step is intentionally
not a hook-materialization step. Harness-specific hook files are handled in the
Codex and Claude adapter sections.

```bash
cd "$SENTINEL_HOME"
. .venv/bin/activate

SENTINEL_HOME_DIR="$SENTINEL_HOME" \
SENTINEL_HARNESS="$SENTINEL_HARNESS" \
SENTINEL_STATE_DIR="$SENTINEL_STATE_DIR" \
SENTINEL_PORT="$SENTINEL_PORT" \
PATH="$SENTINEL_HOME/.venv/bin:$PATH" \
python3 - <<'PY'
import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

project = str(Path(os.environ["PROJECT_PATH"]).expanduser().resolve())
state_dir = Path(os.environ["SENTINEL_STATE_DIR"]).expanduser()
port = int(os.environ["SENTINEL_PORT"])
harness = os.environ["SENTINEL_HARNESS"]

registry_file = state_dir / "registry.json"
registry_file.parent.mkdir(parents=True, exist_ok=True)
if registry_file.exists():
    registry = json.loads(registry_file.read_text())
else:
    registry = {}

registry[project] = {
    "port": port,
    "harness": harness,
    "watched_at": datetime.now(timezone.utc).isoformat(),
}

fd, tmp = tempfile.mkstemp(dir=registry_file.parent, suffix=".tmp")
with os.fdopen(fd, "w") as f:
    json.dump(registry, f, indent=2)
os.replace(tmp, registry_file)

project_id = f"{Path(project).name}-{hashlib.md5(project.encode()).hexdigest()[:6]}"
project_state = state_dir / "projects" / project_id
for mode in [
    "prompt_forge",
    "orange_team",
    "insight_miner",
    "idea_reactor",
    "arch_sentinel",
    "token_economist",
    "red_team",
    "loop_worker",
    "coach",
]:
    (project_state / "modes" / mode).mkdir(parents=True, exist_ok=True)
(project_state / "grpo").mkdir(parents=True, exist_ok=True)

print(project_id)
PY
```

Notify the running daemon to reload the registry:

```bash
TOKEN="$(cat "$SENTINEL_STATE_DIR/daemon-token")"
curl -sf -X POST \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  "http://127.0.0.1:$SENTINEL_PORT/watch" \
  -d "{\"project_path\":\"$PROJECT_PATH\"}" \
  | python3 -m json.tool
```

Verify registry:

```bash
curl -sf -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:$SENTINEL_PORT/projects" \
  | python3 -m json.tool
```

Compute project id:

```bash
PROJECT_ID="$(python3 - <<PY
import hashlib
from pathlib import Path
p = "$PROJECT_PATH"
print(f"{Path(p).name}-{hashlib.md5(p.encode()).hexdigest()[:6]}")
PY
)"
printf 'PROJECT_ID=%s\n' "$PROJECT_ID"
```

Expected: `/projects` contains `PROJECT_ID` and `PROJECT_PATH`.

Current compatibility note: older `start.sh watch` implementations may both
register a project and materialize `.claude/settings.json`. Use the neutral
registry method above for model-agnostic installs. Use `start.sh watch` only
inside a harness adapter section when that adapter explicitly needs its hook
files materialized.

## 12. Phase 7A: Codex Adapter Wiring

Use this section only when `SENTINEL_HARNESS=codex`.

### 12A.1 Codex Files To Inspect

```bash
test "$SENTINEL_HARNESS" = "codex"
codex --version || true
ls -la "$HOME/.codex" || true
[ -f "$HOME/.codex/hooks.json" ] && python3 -m json.tool "$HOME/.codex/hooks.json" >/dev/null && echo "hooks.json ok" || true
[ -f "$HOME/.codex/config.toml" ] && sed -n '1,220p' "$HOME/.codex/config.toml" || true
```

Current Sentinel Codex bridge:

```bash
test -r "$SENTINEL_HOME/codex_hook_bridge.py"
```

### 12A.2 Back Up Codex Hook Config

Codex installations may use `~/.codex/hooks.json`, `~/.codex/config.toml`, or
both. This protocol wires `hooks.json` when available because the current
Sentinel bridge contract is command-hook based and already supports it.

```bash
mkdir -p "$HOME/.codex"
if [ -f "$HOME/.codex/hooks.json" ]; then
  cp "$HOME/.codex/hooks.json" "$HOME/.codex/hooks.json.bak.$(date +%s)"
else
  printf '{ "hooks": {} }\n' > "$HOME/.codex/hooks.json"
  cp "$HOME/.codex/hooks.json" "$HOME/.codex/hooks.json.bak.$(date +%s)"
fi
```

### 12A.3 Idempotently Merge Codex Bridge Hooks

Use the Sentinel virtual environment Python if present. The bridge itself is
stdlib-only today, but pinning the interpreter makes future bridge dependencies
safe.

```bash
CODEX_HOOKS="$HOME/.codex/hooks.json"
BRIDGE_PY="$SENTINEL_HOME/codex_hook_bridge.py"
BRIDGE_PYTHON="$SENTINEL_HOME/.venv/bin/python"
test -x "$BRIDGE_PYTHON" || BRIDGE_PYTHON="$(command -v python3)"

CODEX_HOOKS="$CODEX_HOOKS" \
BRIDGE_PY="$BRIDGE_PY" \
BRIDGE_PYTHON="$BRIDGE_PYTHON" \
SENTINEL_HOME_DIR="$SENTINEL_HOME" \
SENTINEL_STATE_DIR="$SENTINEL_STATE_DIR" \
SENTINEL_PORT="$SENTINEL_PORT" \
python3 - <<'PY'
import json
import os
import shlex
import tempfile
from pathlib import Path

path = Path(os.environ["CODEX_HOOKS"])
bridge = Path(os.environ["BRIDGE_PY"])
python = os.environ["BRIDGE_PYTHON"]
state = os.environ["SENTINEL_STATE_DIR"]
home = os.environ["SENTINEL_HOME_DIR"]
port = os.environ["SENTINEL_PORT"]

data = json.loads(path.read_text())
data.setdefault("hooks", {})

command = " ".join([
    "env",
    "SENTINEL_HARNESS=codex",
    f"SENTINEL_HOME_DIR={shlex.quote(home)}",
    f"SENTINEL_STATE_DIR={shlex.quote(state)}",
    f"SENTINEL_PORT={shlex.quote(port)}",
    shlex.quote(python),
    shlex.quote(str(bridge)),
])

entry = {
    "hooks": [
        {
            "type": "command",
            "command": command,
            "timeout": 3,
        }
    ]
}

events = ["UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"]

for event in events:
    existing = data["hooks"].setdefault(event, [])
    cleaned = []
    for group in existing:
        if not isinstance(group, dict):
            cleaned.append(group)
            continue
        hooks = []
        for hook in group.get("hooks", []):
            hook_command = hook.get("command", "") if isinstance(hook, dict) else ""
            if "codex_hook_bridge.py" in hook_command:
                continue
            hooks.append(hook)
        if hooks:
            next_group = dict(group)
            next_group["hooks"] = hooks
            cleaned.append(next_group)
    cleaned.append(entry)
    data["hooks"][event] = cleaned

fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
with os.fdopen(fd, "w") as f:
    json.dump(data, f, indent=2)
os.replace(tmp, path)
print(f"updated {path}")
PY
```

Verify:

```bash
python3 -m json.tool "$HOME/.codex/hooks.json" >/dev/null
grep -c "codex_hook_bridge.py" "$HOME/.codex/hooks.json"
```

Expected bridge reference count: `4`.

### 12A.4 Codex Hook Trust

Codex may require hook trust approval. If Codex prompts to trust the generated
commands, approve only the four commands that invoke:

```text
codex_hook_bridge.py
```

Do not approve unrelated stale hook paths without inspecting them.

### 12A.5 Codex Synthetic Hook Smoke Test

This bypasses Codex and directly exercises the bridge.

```bash
TOKEN="$(cat "$SENTINEL_STATE_DIR/daemon-token")"

python3 - <<PY | env \
  SENTINEL_HARNESS=codex \
  SENTINEL_HOME_DIR="$SENTINEL_HOME" \
  SENTINEL_STATE_DIR="$SENTINEL_STATE_DIR" \
  SENTINEL_PORT="$SENTINEL_PORT" \
  "$SENTINEL_HOME/.venv/bin/python" "$SENTINEL_HOME/codex_hook_bridge.py"
import json
print(json.dumps({
    "session_id": "sentinel-codex-install-smoke",
    "turn_id": "install-smoke-turn",
    "transcript_path": "",
    "cwd": "$PROJECT_PATH",
    "hook_event_name": "UserPromptSubmit",
    "model": "install-smoke",
    "permission_mode": "install-smoke",
    "prompt": "sentinel codex adapter smoke test"
}))
PY
```

Consume from `loop_worker` to prove the event landed:

```bash
curl -sf -X POST -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:$SENTINEL_PORT/consume/loop_worker?project=$PROJECT_ID&n=20" \
  | python3 -m json.tool
```

Expected:

- JSON response has an `events` array.
- At least one event has session id `sentinel-codex-install-smoke`.
- If no event appears, check `"$SENTINEL_STATE_DIR/codex_bridge_errors.jsonl"`
  and `"$SENTINEL_STATE_DIR/daemon-$SENTINEL_PORT.log"`.

### 12A.6 Codex Real Session Test

Start a new Codex session inside the registered project:

```bash
cd "$PROJECT_PATH"
codex exec --skip-git-repo-check "Use a shell command to print sentinel-real-session-smoke, then stop."
```

Then consume events:

```bash
curl -sf -X POST -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:$SENTINEL_PORT/consume/loop_worker?project=$PROJECT_ID&n=50" \
  | python3 -m json.tool
```

Expected:

- A `UserPromptSubmit` event from the real Codex session.
- A `PreToolUse` event if Codex emitted a tool call.
- A `PostToolUse` event if the command ran.

If only the synthetic event works, the bridge is valid but Codex hook loading
or hook trust is not complete.

## 13. Phase 7B: Claude Adapter Wiring

Use this section only when `SENTINEL_HARNESS=claude`.

Claude Code uses project-local `.claude/settings.json` HTTP hooks.

### 13B.1 Inspect Existing Claude Project Hooks

```bash
test "$SENTINEL_HARNESS" = "claude"
SETTINGS="$PROJECT_PATH/.claude/settings.json"
if [ -f "$SETTINGS" ]; then
  python3 -m json.tool "$SETTINGS" >/dev/null
  cp "$SETTINGS" "$SETTINGS.bak.$(date +%s)"
  python3 -m json.tool "$SETTINGS" | sed -n '1,220p'
else
  mkdir -p "$PROJECT_PATH/.claude"
fi
```

### 13B.2 Register Project And Materialize Hooks

`start.sh watch` handles current Claude HTTP hook materialization and also
refreshes the registry entry. Run it with explicit model-neutral Sentinel
paths:

```bash
cd "$SENTINEL_HOME"
. .venv/bin/activate

SENTINEL_HOME_DIR="$SENTINEL_HOME" \
SENTINEL_HARNESS=claude \
SENTINEL_STATE_DIR="$SENTINEL_STATE_DIR" \
SENTINEL_PORT="$SENTINEL_PORT" \
PATH="$SENTINEL_HOME/.venv/bin:$PATH" \
./start.sh watch "$PROJECT_PATH"
```

If the project is not a Git repository and the operator explicitly approves
watching it anyway:

```bash
SENTINEL_HOME_DIR="$SENTINEL_HOME" \
SENTINEL_HARNESS=claude \
SENTINEL_STATE_DIR="$SENTINEL_STATE_DIR" \
SENTINEL_PORT="$SENTINEL_PORT" \
PATH="$SENTINEL_HOME/.venv/bin:$PATH" \
./start.sh watch "$PROJECT_PATH" --force
```

Verify:

```bash
python3 -m json.tool "$PROJECT_PATH/.claude/settings.json" >/dev/null
grep -c "/hook/" "$PROJECT_PATH/.claude/settings.json"
grep -c "sentinel_harness=claude" "$PROJECT_PATH/.claude/settings.json"
```

Expected:

- `settings.json` is valid JSON.
- Sentinel hook URLs point at `127.0.0.1:$SENTINEL_PORT`.
- Sentinel hook URLs include ownership markers for the Claude harness.

### 13B.3 Claude Synthetic HTTP Smoke Test

This bypasses Claude and directly exercises the daemon HTTP hook endpoint.

```bash
TOKEN="$(cat "$SENTINEL_STATE_DIR/daemon-token")"
curl -sf -X POST \
  "http://127.0.0.1:$SENTINEL_PORT/hook/user_prompt?_token=$TOKEN" \
  -H "Content-Type: application/json" \
  -d "{
    \"session_id\":\"sentinel-claude-install-smoke\",
    \"cwd\":\"$PROJECT_PATH\",
    \"prompt\":\"sentinel claude adapter smoke test\"
  }" | python3 -m json.tool
```

Consume:

```bash
curl -sf -X POST -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:$SENTINEL_PORT/consume/loop_worker?project=$PROJECT_ID&n=20" \
  | python3 -m json.tool
```

Expected: an event with session id `sentinel-claude-install-smoke`.

### 13B.4 Claude Real Session Test

Start Claude Code from the registered project and perform one harmless command.
Then consume events from Sentinel.

```bash
cd "$PROJECT_PATH"
claude
```

Ask Claude to run:

```text
Use a shell command to print sentinel-real-session-smoke, then stop.
```

Then:

```bash
curl -sf -X POST -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:$SENTINEL_PORT/consume/loop_worker?project=$PROJECT_ID&n=50" \
  | python3 -m json.tool
```

Expected: real Claude session events appear for `PROJECT_ID`.

## 14. Phase 8: Mode Terminals

Do not launch mode terminals until observation is proven.

### 14.1 Supported Modes

Current mode names use underscores:

```text
coach
orange_team
prompt_forge
insight_miner
idea_reactor
arch_sentinel
token_economist
red_team
loop_worker
```

### 14.2 Launch A Mode In The Current Shell

This is the safest model-neutral launch form because all environment variables
are explicit.

```bash
cd "$SENTINEL_HOME"
. .venv/bin/activate

SENTINEL_HOME_DIR="$SENTINEL_HOME" \
SENTINEL_HARNESS="$SENTINEL_HARNESS" \
SENTINEL_STATE_DIR="$SENTINEL_STATE_DIR" \
SENTINEL_PORT="$SENTINEL_PORT" \
PATH="$SENTINEL_HOME/.venv/bin:$PATH" \
./start.sh mode orange_team "$PROJECT_PATH"
```

For Codex-backed mode terminals, verify the generated terminal directory has:

```text
AGENTS.md
.codex/config.toml
.codex/bridge_wrapper.sh
```

For Claude-backed mode terminals, verify it has:

```text
CLAUDE.md
.claude/settings.json
```

### 14.3 Loop Worker Mission Rule

Loop Worker must not invent its mission. Before expecting it to inject useful
guidance, declare a user-approved mission.

Compute `PROJECT_ID` as above, then:

```bash
TOKEN="$(cat "$SENTINEL_STATE_DIR/daemon-token")"
curl -sf -X POST \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  "http://127.0.0.1:$SENTINEL_PORT/loop_worker/declare_mission" \
  -d "{
    \"project\":\"$PROJECT_ID\",
    \"objective\":\"<operator-provided objective>\",
    \"constraints\":[\"<operator-provided constraint>\"],
    \"non_goals\":[\"<operator-provided non-goal>\"],
    \"acceptance_criteria\":[
      {
        \"id\":\"A1\",
        \"description\":\"<operator-provided verifiable done condition>\"
      }
    ],
    \"current_phase\":\"<operator-provided phase>\",
    \"next_allowed_action\":\"<operator-provided bounded next step>\"
  }" | python3 -m json.tool
```

If the operator did not provide the mission fields, stop and ask for them.

Verify:

```bash
curl -sf -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:$SENTINEL_PORT/loop_worker/mission?project=$PROJECT_ID" \
  | python3 -m json.tool
```

## 15. Phase 9: Status Commands

General status:

```bash
SENTINEL_HOME_DIR="$SENTINEL_HOME" \
SENTINEL_HARNESS="$SENTINEL_HARNESS" \
SENTINEL_STATE_DIR="$SENTINEL_STATE_DIR" \
SENTINEL_PORT="$SENTINEL_PORT" \
PATH="$SENTINEL_HOME/.venv/bin:$PATH" \
"$SENTINEL_HOME/status.sh"
```

Daemon health:

```bash
curl -sf "http://127.0.0.1:$SENTINEL_PORT/health" | python3 -m json.tool
```

Projects:

```bash
TOKEN="$(cat "$SENTINEL_STATE_DIR/daemon-token")"
curl -sf -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:$SENTINEL_PORT/projects" \
  | python3 -m json.tool
```

Queue:

```bash
curl -sf -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:$SENTINEL_PORT/queue/loop_worker?project=$PROJECT_ID" \
  | python3 -m json.tool
```

Consume:

```bash
curl -sf -X POST -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:$SENTINEL_PORT/consume/loop_worker?project=$PROJECT_ID&n=20" \
  | python3 -m json.tool
```

Important: `/consume/{mode}` is a `POST` route in the current daemon.

## 16. Phase 10: Stop And Restart

Stop:

```bash
SENTINEL_HOME_DIR="$SENTINEL_HOME" \
SENTINEL_HARNESS="$SENTINEL_HARNESS" \
SENTINEL_STATE_DIR="$SENTINEL_STATE_DIR" \
SENTINEL_PORT="$SENTINEL_PORT" \
PATH="$SENTINEL_HOME/.venv/bin:$PATH" \
"$SENTINEL_HOME/stop.sh"
```

Restart:

```bash
cd "$SENTINEL_HOME"
. .venv/bin/activate
SENTINEL_HOME_DIR="$SENTINEL_HOME" \
SENTINEL_HARNESS="$SENTINEL_HARNESS" \
SENTINEL_STATE_DIR="$SENTINEL_STATE_DIR" \
SENTINEL_PORT="$SENTINEL_PORT" \
PATH="$SENTINEL_HOME/.venv/bin:$PATH" \
./start.sh daemon
```

Verify token did not disappear:

```bash
test -s "$SENTINEL_STATE_DIR/daemon-token"
```

## 17. Troubleshooting

### 17.1 Daemon Health Fails

Commands:

```bash
tail -n 120 "$SENTINEL_STATE_DIR/daemon-$SENTINEL_PORT.log"
cat "$SENTINEL_STATE_DIR/daemon-$SENTINEL_PORT.pid" 2>/dev/null || true
lsof -nP -iTCP:"$SENTINEL_PORT" -sTCP:LISTEN || true
```

Likely causes:

- Python dependencies not installed in the interpreter used by `start.sh`.
- Port collision.
- Wrong `SENTINEL_HOME_DIR`.
- Daemon process is alive but unhealthy.

Fix order:

1. Ensure `PATH="$SENTINEL_HOME/.venv/bin:$PATH"`.
2. Check port listener.
3. Stop stale daemon with the matching `SENTINEL_STATE_DIR` and `SENTINEL_PORT`.
4. Restart and re-check `/health`.

### 17.2 Events Route To Global Instead Of Project

Check:

```bash
curl -sf -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:$SENTINEL_PORT/projects" \
  | python3 -m json.tool
```

Cause: project not registered, wrong `cwd` in hook payload, or project path
does not prefix the session cwd.

Fix for a model-agnostic install:

```bash
# Re-run the neutral registry flow from Section 11, then notify /watch again.
```

Then rerun the synthetic hook with `cwd` equal to a path inside
`PROJECT_PATH`.

### 17.3 Codex Synthetic Works But Real Session Does Not

Check:

```bash
python3 -m json.tool "$HOME/.codex/hooks.json" >/dev/null
grep -n "codex_hook_bridge.py" "$HOME/.codex/hooks.json"
tail -n 80 "$SENTINEL_STATE_DIR/codex_bridge_errors.jsonl" 2>/dev/null || true
```

Likely causes:

- Codex did not load `hooks.json`.
- Hook trust was not granted.
- Another Codex config source overrides hooks.
- Real session ran from a different `CODEX_HOME`.

Ask Codex to show its loaded hook source only if local files do not explain the
failure.

### 17.4 Token Mismatch

Symptoms:

- Hook request returns `401`.
- Bridge logs connection or auth errors.

Check:

```bash
TOKEN="$(cat "$SENTINEL_STATE_DIR/daemon-token")"
grep -R "$TOKEN" "$PROJECT_PATH/.claude/settings.json" "$HOME/.codex/hooks.json" 2>/dev/null || true
```

Fix:

- Re-run hook materialization or Codex merge for the current daemon token.
- Do not delete `daemon-token` unless deliberately rotating credentials.

### 17.5 Legacy Path Leakage

Check for hardcoded legacy paths in generated configs:

```bash
grep -R "$HOME/.claude/sentinel" \
  "$HOME/.codex/hooks.json" \
  "$PROJECT_PATH/.claude/settings.json" \
  "$SENTINEL_STATE_DIR" 2>/dev/null || true
```

If found in generated hook commands, replace with `SENTINEL_HOME`.

If found in old design docs, leave them alone unless the task is documentation
cleanup.

### 17.6 Mode Terminal Opens With Wrong Harness

Avoid launchers that drop environment. Prefer explicit `start.sh mode` command
from Section 14.2.

Verify terminal state:

```bash
echo "$SENTINEL_HARNESS"
echo "$SENTINEL_HOME_DIR"
echo "$SENTINEL_STATE_DIR"
echo "$SENTINEL_PORT"
```

Expected values must match the adapter being installed.

## 18. Future Harness Adapter Protocol

For a new harness, create an adapter plan before editing config. The plan must
answer every item below.

```yaml
harness_name: "<short lowercase name>"
state_dir: "~/.sentinel/state/<harness_name>"
port: "<unique local port>"
hook_config_file: "<path or discovery command>"
hook_config_format: "json|toml|yaml|other"
hook_handler_kind: "command|http|both|unknown"
events:
  user_prompt:
    native_event_name: "<name>"
    required_fields:
      - "session_id"
      - "cwd"
      - "prompt"
  pre_tool:
    native_event_name: "<name>"
    required_fields:
      - "session_id"
      - "cwd"
      - "tool_name"
      - "tool_input"
  post_tool:
    native_event_name: "<name>"
    required_fields:
      - "session_id"
      - "cwd"
      - "tool_name"
      - "tool_input"
      - "tool_output_summary"
  stop:
    native_event_name: "<name>"
    required_fields:
      - "session_id"
      - "cwd"
      - "transcript_path"
bridge:
  path: "~/.sentinel/<harness>_hook_bridge.py"
  failure_policy: "return zero; log errors; never block harness"
validation:
  synthetic_event_command: "<exact command>"
  real_session_command: "<exact command>"
```

The adapter is not ready if any field above is unknown.

## 19. Completion Audit

Before declaring success, build this checklist and fill it with actual
evidence.

```text
Objective:
Install Sentinel in a model-agnostic way for harness <harness> on this machine.

Required evidence:
[ ] Sentinel home exists and is not provider-shaped unless explicitly approved.
[ ] Sentinel checkout has start.sh, daemon.py, requirements.txt.
[ ] Python venv exists and imports required packages.
[ ] SENTINEL_HOME_DIR is explicit in every daemon/hook/mode command.
[ ] SENTINEL_STATE_DIR is under ~/.sentinel/state/<harness> or explicitly approved.
[ ] SENTINEL_PORT matches harness adapter and health endpoint is live.
[ ] daemon-token exists under SENTINEL_STATE_DIR.
[ ] Target PROJECT_PATH is specific and registered.
[ ] /projects returns PROJECT_ID for PROJECT_PATH.
[ ] Hook config was backed up before edit.
[ ] Hook config parses after edit.
[ ] Hook config contains exactly the intended Sentinel hooks for this harness.
[ ] Synthetic hook event appears through /consume/loop_worker.
[ ] Real harness session event appears through /consume/loop_worker.
[ ] Mode terminal launch, if requested, uses the same harness env.
[ ] Loop Worker mission, if requested, was explicitly provided by operator.
[ ] No checker/ path was touched or reintroduced.
[ ] No unrelated user config was removed.
```

## 20. Required Final Report

The installing LLM must finish with this report. Do not omit failed checks.

```text
Sentinel install report

Sentinel home:
Repository remote:
Repository commit:
Harness:
State dir:
Port:
Python:
Venv:
Daemon health:
Token file:
Project path:
Project id:
Hook config edited:
Hook backup:
Synthetic smoke result:
Real session smoke result:
Mode terminals launched:
Loop Worker mission:
Files changed:
Files intentionally not touched:
Known limitations:
Next manual action:
```

If any field is unknown, the install is not complete. Continue investigating or
report a blocker.

## 21. Codex Happy Path Example

This section is a Codex compact reference only. Do not use it instead of the
full protocol when installing on a new machine, and do not treat these Codex
variables as generic defaults for other harnesses.

```bash
export SENTINEL_HOME="$HOME/.sentinel"
export SENTINEL_STATE_ROOT="$HOME/.sentinel/state"
export SENTINEL_HARNESS="codex"
export SENTINEL_STATE_DIR="$SENTINEL_STATE_ROOT/codex"
export SENTINEL_PORT="9101"
export SENTINEL_HOME_DIR="$SENTINEL_HOME"

git clone git@github.com:mergimg0/sentinel.git "$SENTINEL_HOME"
cd "$SENTINEL_HOME"
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt

PATH="$SENTINEL_HOME/.venv/bin:$PATH" ./start.sh daemon
curl -sf "http://127.0.0.1:$SENTINEL_PORT/health" | python3 -m json.tool

export PROJECT_PATH="/absolute/path/to/project"
# Register the project with the neutral registry flow in Section 11.
```

Then run the harness-specific hook wiring and smoke tests from Sections 12 or
13.
