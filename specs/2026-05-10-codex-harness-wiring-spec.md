# Codex Harness Wiring Spec

**Date:** 2026-05-10
**Status:** ready to execute
**Audience:** the operator (human or agent) wiring the Codex harness into the Sentinel observer daemon globally for this machine. Once executed, every codex session on this machine emits hook events to the codex Sentinel daemon (port 9101); per-project state is segregated server-side by `cwd` → `PROJECT_ID`.

This spec is harness-global and project-agnostic. There is no per-project step in §1–§3; only §4 (mission declaration) is project-scoped, and that's optional and can be repeated per-project.

---

## 0. Pinned facts (do not re-derive)

| Item                          | Value                                                                |
|-------------------------------|----------------------------------------------------------------------|
| Sentinel code home            | `/Users/mergimg0/.claude/sentinel` (harness-agnostic; misleading name) |
| Codex daemon port             | `9101`                                                               |
| Codex daemon state dir        | `~/.codex/state/sentinel`                                            |
| Codex daemon token            | `~/.codex/state/sentinel/daemon-token`                               |
| Codex hook config (global)    | `~/.codex/hooks.json`                                                |
| Codex hook bridge script      | `/Users/mergimg0/.claude/sentinel/codex_hook_bridge.py`              |
| Loop Worker mode dir          | `/Users/mergimg0/.claude/sentinel/modes/loop_worker`                 |

`PROJECT_ID` formula (verified at `lib/terminals.sh:314-319`):
`<basename(project_path)>-<md5(project_path).hexdigest()[:6]>`. Daemon derives this from the `cwd` field in each hook payload — no client-side config needed.

The codex daemon must already be running. Verify via:
```bash
curl -s http://127.0.0.1:9101/health | python3 -m json.tool
```
If it does not return `{"status":"ok", ...}` with `loop_worker` in `modes`, escalate. Do not start it yourself unless you know how the harness env (`SENTINEL_HARNESS=codex`) is propagated to the daemon process.

---

## 1. Pre-flight checks

Run these and confirm before touching configuration. Abort if any fail:

```bash
# (a) bridge script exists and is readable
test -r /Users/mergimg0/.claude/sentinel/codex_hook_bridge.py || { echo "FAIL: bridge missing"; exit 1; }

# (b) codex daemon is healthy and exposes loop_worker
curl -s http://127.0.0.1:9101/health | python3 -m json.tool

# (c) codex daemon token exists
test -s ~/.codex/state/sentinel/daemon-token || { echo "FAIL: token missing"; exit 1; }

# (d) hooks.json exists and is parseable
python3 -m json.tool ~/.codex/hooks.json > /dev/null && echo "hooks.json OK"

# (e) backup current hooks.json before editing
cp ~/.codex/hooks.json ~/.codex/hooks.json.bak.$(date +%s)
```

---

## 2. Patch `~/.codex/hooks.json`

Codex's hook schema (verified by reading the existing file): a top-level object with a `hooks` key, then per-event arrays. Each entry has an optional `matcher` and a `hooks` list of `{type, command, timeout?}`.

Add **one bridge invocation per Sentinel-relevant event**, merged into the existing arrays — do not replace the file. The bridge reads codex's hook JSON on stdin and POSTs to the daemon. It is non-blocking: every error path returns exit 0 (verified at `codex_hook_bridge.py:7`).

The `env SENTINEL_HARNESS=codex` prefix is **load-bearing** — without it the bridge resolves port 9100 (claude daemon) instead of 9101. See `codex_hook_bridge.py:43-57`.

### 2.1 Entries to add

Append a new entry (no `matcher` — fires for all tool/prompt activity) to each of these four event arrays under `"hooks"`:

```json
{
  "hooks": [
    {
      "type": "command",
      "command": "env SENTINEL_HARNESS=codex python3 '/Users/mergimg0/.claude/sentinel/codex_hook_bridge.py'",
      "timeout": 3
    }
  ]
}
```

Add it to:
- `hooks.UserPromptSubmit`
- `hooks.PreToolUse`
- `hooks.PostToolUse`
- `hooks.Stop`

Do **not** add to `SessionStart` — the bridge has no endpoint mapping for it (verified at `codex_hook_bridge.py:77-84`); it would silently no-op but adds latency.

### 2.2 Atomic write recipe

Do not hand-edit the JSON. Use this Python merge so existing entries are preserved and the operation is idempotent (re-running is safe):

```bash
python3 - <<'PYEOF'
import json, os, tempfile
from pathlib import Path

path = Path.home() / ".codex" / "hooks.json"
data = json.loads(path.read_text())

bridge_entry = {
    "hooks": [{
        "type": "command",
        "command": "env SENTINEL_HARNESS=codex python3 '/Users/mergimg0/.claude/sentinel/codex_hook_bridge.py'",
        "timeout": 3,
    }]
}

events = ["UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"]
data.setdefault("hooks", {})

def already_wired(arr):
    for entry in arr:
        for h in entry.get("hooks", []):
            if "codex_hook_bridge.py" in h.get("command", ""):
                return True
    return False

for ev in events:
    arr = data["hooks"].setdefault(ev, [])
    if already_wired(arr):
        print(f"SKIP {ev}: bridge already wired")
        continue
    arr.append(bridge_entry)
    print(f"ADDED {ev}")

# Atomic write
fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
with os.fdopen(fd, "w") as f:
    json.dump(data, f, indent=2)
os.replace(tmp, path)
print(f"\nWrote {path}")
PYEOF
```

---

## 3. Verify the wire

### 3.1 Confirm hooks.json is valid JSON and contains the bridge

```bash
python3 -m json.tool ~/.codex/hooks.json > /dev/null && echo "JSON OK"
grep -c "codex_hook_bridge.py" ~/.codex/hooks.json   # expect: 4
```

### 3.2 Smoke-test the bridge directly

This bypasses codex and calls the bridge with a synthetic UserPromptSubmit payload. It should return immediately (exit 0) and produce a daemon log line. Substitute `<some_project_path>` with any directory you've used recently (your home dir is fine for the smoke test).

```bash
SMOKE_CWD="$HOME"  # any path; daemon will derive a PROJECT_ID from it
echo "{
  \"session_id\": \"wiring-smoke-test\",
  \"cwd\": \"$SMOKE_CWD\",
  \"hook_event_name\": \"UserPromptSubmit\",
  \"prompt\": \"codex harness wiring smoke test\"
}" | env SENTINEL_HARNESS=codex python3 /Users/mergimg0/.claude/sentinel/codex_hook_bridge.py
echo "exit=$?"
```

Expected: `exit=0`, no traceback. Then check the daemon received it. Compute the smoke `PROJECT_ID` (or just inspect the daemon's event_log directly):

```bash
TOKEN=$(cat ~/.codex/state/sentinel/daemon-token)
SMOKE_PID=$(python3 -c "
import hashlib
from pathlib import Path
p = '$SMOKE_CWD'
h = hashlib.md5(p.encode()).hexdigest()[:6]
print(f'{Path(p).name}-{h}')
")
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:9101/consume/loop_worker?project=$SMOKE_PID&n=5" \
  | python3 -m json.tool
```

Expected: at least one event with `session_id: "wiring-smoke-test"`.

If empty: tail `~/.codex/state/sentinel/daemon-9101.log` for HTTP errors. Common failure: token mismatch (regenerated daemon dropped the old token).

### 3.3 End-to-end test from a fresh codex session

After the patch is in place, the *next* codex session you start in **any** project should automatically POST events.

1. `cd` into any project directory.
2. Start codex (`codex` or `codex exec`).
3. Run any tool call (e.g. ask it to `bash echo hello`).
4. From a separate shell, query the daemon:

```bash
TOKEN=$(cat ~/.codex/state/sentinel/daemon-token)
PROJECT_PATH="<the cwd you used in step 1>"
PID=$(python3 -c "
import hashlib
from pathlib import Path
p = '$PROJECT_PATH'
h = hashlib.md5(p.encode()).hexdigest()[:6]
print(f'{Path(p).name}-{h}')
")
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:9101/consume/loop_worker?project=$PID&n=20" \
  | python3 -m json.tool
```

Expected: a `PreToolUse` and `PostToolUse` event pair (and a `UserPromptSubmit` if you sent the codex session a prompt) tagged with the codex session's id.

---

## 4. Declare a mission contract (optional, per-project)

A Loop Worker without a mission stays silent on principle (mode prompt enforces this — `modes/loop_worker/prompt.md`, "If no mission is declared (404), do NOT inject"). To get value out of the Loop Worker for a specific project, declare a mission for that project.

Compute the project's `PROJECT_ID`:

```bash
PROJECT_PATH="<absolute path to the project>"
PID=$(python3 -c "
import hashlib
from pathlib import Path
p = '$PROJECT_PATH'
h = hashlib.md5(p.encode()).hexdigest()[:6]
print(f'{Path(p).name}-{h}')
")
echo "PID=$PID"
```

Declare:

```bash
TOKEN=$(cat ~/.codex/state/sentinel/daemon-token)
curl -s -X POST -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  "http://127.0.0.1:9101/loop_worker/declare_mission" \
  -d "{
    \"project\": \"$PID\",
    \"objective\": \"<one sentence describing the long-horizon goal>\",
    \"constraints\": [\"<rule 1>\", \"<rule 2>\"],
    \"non_goals\": [\"<thing not being built>\"],
    \"acceptance_criteria\": [
      {\"id\": \"A1\", \"description\": \"<concrete done condition naming a verifiable artifact>\"}
    ],
    \"current_phase\": \"<short phase name>\",
    \"next_allowed_action\": \"<bounded next step>\"
  }" | python3 -m json.tool
```

Verify:

```bash
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:9101/loop_worker/mission?project=$PID" \
  | python3 -m json.tool
```

If the operator (human or agent) cannot draft a precise mission cold, **do not invent one** — surface a request to the user. The Loop Worker prompt explicitly forbids modes from inventing missions on the user's behalf.

This step can be repeated for each project that should be observed under a mission.

---

## 5. Out of scope for this spec

These are deliberately **not** part of this wiring task. Flag them to the user separately if asked:

1. **Stale `/Users/mghome/...` paths in `~/.codex/hooks.json`.** The pre-existing config (before this spec runs) references a non-existent home directory (`mghome` ≠ `mergimg0`). Those hooks are silently broken — codex tries them, files don't exist, codex moves on with non-zero exit codes. The merge script in §2.2 leaves them untouched on purpose; fixing them is a separate decision.
2. **Per-project hook scoping.** This spec wires the bridge globally — every codex session on this machine, in every project, will POST to the codex daemon. Project isolation happens server-side: the daemon derives `PROJECT_ID` from `cwd` so events from different projects land in their own buckets. If stricter scoping is later required, the bridge would need a `cwd` allowlist.
3. **Spawning Sentinel mode terminals (Loop Worker, Orange Team, etc.).** This spec only wires *observation*. Mode terminals are spawned separately via `start.sh launch-mode <mode>` (claude harness default) or `SENTINEL_HARNESS=codex start.sh mode <mode> <project_path>` (codex-backed mode terminal). Note that `launch-mode` does not propagate `SENTINEL_HARNESS` to the spawned Terminal.app window — that's a separate gap to address if codex-backed mode terminals are wanted.
4. **Migrating `lib/watch.sh` to be harness-aware.** A proper fix would let `/sentinel-watch` write to `~/.codex/hooks.json` when `SENTINEL_HARNESS=codex`, making this entire spec a single slash command. Not done here — out of scope.
5. **Renaming the Sentinel code home.** The code lives at `~/.claude/sentinel/` for legacy reasons; the path is misleading because Sentinel serves both harnesses. A rename to a harness-neutral location (e.g., `~/.local/share/sentinel/`) would fix the smell but is a separate refactor with hardcoded references in `lib/env.sh:28` and `scoring.py:491`.

---

## 6. Done definition

You are done when **all** of the following hold:

- [ ] Pre-flight checks (§1) all pass.
- [ ] `~/.codex/hooks.json` is valid JSON, contains exactly 4 references to `codex_hook_bridge.py`, and a backup exists.
- [ ] Smoke test in §3.2 returns `exit=0` and the synthetic event appears via `/consume/loop_worker`.
- [ ] A real-session test (§3.3) shows `PreToolUse`/`PostToolUse` events from a new codex session arriving on the codex daemon.
- [ ] (Optional) For at least one project that should be mission-observed, §4 has been completed and `GET /loop_worker/mission` returns the declared contract.

Report each check's status back to the user. Do not proceed past §3 if §3.2 fails — escalate.
