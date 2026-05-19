# FIX: start.sh watch — 3 bugs, 1 dependency chain blocker

`./start.sh watch <project>` has been **100% broken** since commit 213e724 (April 1, 02:03 +0100). Three bugs compound into a critical blocker that prevents deploying auth-token-bearing hooks to any project.

---

## Bug 1: `local` outside function crashes bash (CRITICAL)

**File:** `start.sh`, lines 677-678
**Symptom:** `start.sh: line 677: local: can only be used in a function` → immediate exit (set -euo pipefail on line 12)

The `case` block at line 669 is NOT a function. Bash 3.2.57 (macOS default) rejects `local` at top level:

```bash
# BROKEN — lines 677-678 (inside case block, NOT inside a function):
    watch)
        project_path="${2:-$(pwd)}"
        force_flag="${3:-}"
        local token=""                    # ← CRASH: local outside function
        local token_file="$STATE_DIR/daemon-token"  # ← unreachable
```

**Fix:** Replace `local` with plain variable assignment. These are top-level script variables in a case block, not function-scoped locals:

```bash
# Lines 677-678: change from:
        local token=""
        local token_file="$STATE_DIR/daemon-token"

# To:
        token=""
        token_file="$STATE_DIR/daemon-token"
```

---

## Bug 2: `hooks_json` in watch_project() is dead code (MEDIUM)

**File:** `start.sh`, lines 480-486 (inside `watch_project()` function)
**Symptom:** `hooks_json` is assigned as a local bash variable but never used by anything. The Python script at line 496 reads `os.environ.get("SENTINEL_HOOKS_JSON", "")` — it reads the **environment variable**, not the bash local.

```bash
# Line 480-486 (inside watch_project()):
    local hooks_json                      # ← local variable, NOT in environment
    local token=""
    local token_file="$STATE_DIR/daemon-token"
    if [ -f "$token_file" ]; then
        token=$(cat "$token_file")
    fi
    hooks_json=$(echo "$SENTINEL_HOOKS_JSON" | sed "s/SENTINEL_PORT_PLACEHOLDER/...")
    # ↑ This computed value is NEVER read by anything.
    #   The Python heredoc at line 496 reads os.environ.get("SENTINEL_HOOKS_JSON")
    #   which is the RAW template (with placeholders still in it) unless exported.
```

The Python script at line 496:
```python
hooks_json = os.environ.get("SENTINEL_HOOKS_JSON", "")  # reads ENV, not bash local
```

**Problem:** A bash `local` variable is NOT visible to child processes. Only `export`ed variables appear in `os.environ`. The `export SENTINEL_HOOKS_JSON` at line 682 (in the case block) is **unreachable** due to Bug 1's crash.

**Fix:** Move the token-reading, sed substitution, and `export` into `watch_project()` itself. Delete lines 480-486 (dead locals) and replace with:

```bash
# Replace lines 480-486 in watch_project() with:
    local token=""
    local token_file="$STATE_DIR/daemon-token"
    if [ -f "$token_file" ]; then
        token=$(cat "$token_file")
    fi
    export SENTINEL_HOOKS_JSON
    SENTINEL_HOOKS_JSON=$(echo "$SENTINEL_HOOKS_JSON" | \
        sed "s/SENTINEL_PORT_PLACEHOLDER/$SENTINEL_PORT/g" | \
        sed "s/SENTINEL_TOKEN_PLACEHOLDER/$token/g")
```

The `export` makes `SENTINEL_HOOKS_JSON` visible to the Python subprocess. The sed substitution replaces the placeholders with actual values BEFORE Python reads it.

---

## Bug 3: Case block lines 676-683 are redundant dead code (INFO)

**File:** `start.sh`, lines 676-683

After fixing Bugs 1 and 2 by moving everything into `watch_project()`, the case block token-reading + export becomes dead code:

```bash
# Lines 676-683 — DELETE ENTIRELY after fixing watch_project():
        # Export hooks JSON with port + token substituted for the Python script
        local token=""                    # was Bug 1
        local token_file="$STATE_DIR/daemon-token"
        if [ -f "$token_file" ]; then
            token=$(cat "$token_file")
        fi
        export SENTINEL_HOOKS_JSON        # now done in watch_project()
        SENTINEL_HOOKS_JSON=$(echo "$SENTINEL_HOOKS_JSON" | sed "s/...")  # now done in watch_project()
```

**Fix:** Replace lines 673-684 with just:

```bash
    watch)
        project_path="${2:-$(pwd)}"
        force_flag="${3:-}"
        watch_project "$project_path" "$force_flag"
        ;;
```

---

## Exact Changes

### Change 1: `watch_project()` — replace lines 479-486

**BEFORE** (lines 479-486):
```bash
    # Generate hooks JSON with correct port and auth token
    local hooks_json
    local token=""
    local token_file="$STATE_DIR/daemon-token"
    if [ -f "$token_file" ]; then
        token=$(cat "$token_file")
    fi
    hooks_json=$(echo "$SENTINEL_HOOKS_JSON" | sed "s/SENTINEL_PORT_PLACEHOLDER/$SENTINEL_PORT/g" | sed "s/SENTINEL_TOKEN_PLACEHOLDER/$token/g")
```

**AFTER:**
```bash
    # Read daemon auth token and substitute into hooks template.
    # SENTINEL_HOOKS_JSON must be exported so the Python subprocess
    # (which reads os.environ.get("SENTINEL_HOOKS_JSON")) can see it.
    local token=""
    local token_file="$STATE_DIR/daemon-token"
    if [ -f "$token_file" ]; then
        token=$(cat "$token_file")
    fi
    export SENTINEL_HOOKS_JSON
    SENTINEL_HOOKS_JSON=$(echo "$SENTINEL_HOOKS_JSON" | sed "s/SENTINEL_PORT_PLACEHOLDER/$SENTINEL_PORT/g" | sed "s/SENTINEL_TOKEN_PLACEHOLDER/$token/g")
```

### Change 2: case block — replace lines 673-684

**BEFORE** (lines 673-684):
```bash
    watch)
        project_path="${2:-$(pwd)}"
        force_flag="${3:-}"
        # Export hooks JSON with port + token substituted for the Python script
        local token=""
        local token_file="$STATE_DIR/daemon-token"
        if [ -f "$token_file" ]; then
            token=$(cat "$token_file")
        fi
        export SENTINEL_HOOKS_JSON
        SENTINEL_HOOKS_JSON=$(echo "$SENTINEL_HOOKS_JSON" | sed "s/SENTINEL_PORT_PLACEHOLDER/$SENTINEL_PORT/g" | sed "s/SENTINEL_TOKEN_PLACEHOLDER/$token/g")
        watch_project "$project_path" "$force_flag"
        ;;
```

**AFTER:**
```bash
    watch)
        project_path="${2:-$(pwd)}"
        force_flag="${3:-}"
        watch_project "$project_path" "$force_flag"
        ;;
```

---

## Verification

After applying both changes, run:

```bash
# 1. Syntax check (must not error)
bash -n start.sh

# 2. Dry-run watch on a test directory
mkdir -p /tmp/sentinel-test-fix && cd /tmp/sentinel-test-fix && git init
cd ~/.claude/sentinel && ./start.sh watch /tmp/sentinel-test-fix --force

# 3. Verify hooks contain actual token (not placeholder)
cat /tmp/sentinel-test-fix/.claude/settings.json | python3 -c "
import json, sys
settings = json.load(sys.stdin)
for event_type, entries in settings.get('hooks', {}).items():
    for entry in entries:
        for hook in entry.get('hooks', []):
            url = hook.get('url', '')
            assert 'SENTINEL_PORT_PLACEHOLDER' not in url, f'Port placeholder not substituted in {url}'
            assert 'SENTINEL_TOKEN_PLACEHOLDER' not in url, f'Token placeholder not substituted in {url}'
            assert '?_token=' in url, f'Token param missing from {url}'
            print(f'  OK: {event_type} → {url[:80]}...')
print('All hooks verified.')
"

# 4. Cleanup
rm -rf /tmp/sentinel-test-fix
```

---

## Dependency Chain Context

This fix unblocks the auth token deployment pipeline:

```
OT-AUTH-001 (daemon requires auth on /hook/* endpoints)
    → hooks need ?_token= in URLs
        → existing projects need re-watching to get new hook URLs
            → ./start.sh watch must work  ← THIS FIX
```

After this fix, re-watch all 3 projects to deploy token-bearing hooks:

```bash
cd ~/.claude/sentinel
./start.sh watch /Users/mghome/projects/forgestream
./start.sh watch /Users/mghome/projects/proofforge
./start.sh watch /Users/mghome/projects/stone-and-co-dashboard
```

This will overwrite their `.claude/settings.json` hook URLs with versions containing `?_token=<actual-token>`, enabling authenticated hook delivery.
