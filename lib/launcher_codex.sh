#!/bin/bash
# launcher_codex.sh — start (or resume) a Codex session for a Sentinel mode terminal.
#
# Args:
#   $1  terminal_dir  per-terminal isolated working dir (has AGENTS.md / CLAUDE.md, .codex/)
#   $2  project_path  watched project path (used as --add-dir for fresh sessions)
#   $3  mode          mode name (e.g. arch_sentinel)
#   $4  prompt        optional first prompt; if set, runs `codex exec` (or
#                     `codex exec resume` when last_session.json exists);
#                     if absent, runs interactive `codex`.
#
# D10 option (a): persisted session_id resume.
#   Cycle 1 (no last_session.json): codex exec -C $terminal_dir
#       --add-dir $project_path --skip-git-repo-check
#       --dangerously-bypass-approvals-and-sandbox "$prompt"
#   Cycle 2+ (last_session.json exists): cd $terminal_dir; codex exec resume
#       --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox
#       <session_id> "$prompt"
#
# Q3 verdict (verified against openai/codex rust-v0.128.0 cli source):
#   `codex exec resume` does NOT accept -C / --add-dir. cwd is rebuilt from
#   the parent shell's pwd — so we cd into terminal_dir before resume.
#   --add-dir is NOT preserved across resume; the resumed session's writable
#   scope is whatever cycle 2's config gives. We pass
#   --dangerously-bypass-approvals-and-sandbox so the resumed session has
#   full file access (matches cycle 1's effective scope).
#   (Note: interactive `codex resume` (no `exec` subcommand) DOES accept
#   -C / --add-dir, but we don't use it here because the auto-consume
#   continuity story is built on `codex exec` rollouts. If a future phase
#   wires interactive resume, that's where -C/--add-dir would carry through.)
# NOTE: do NOT `set -e` here. We always want capture to run after
# `codex` exits, regardless of return code, so the next auto-consume
# cycle can resume the just-ended session rather than the previous one.
set -uo pipefail

# shellcheck source=env.sh
source "$(dirname "${BASH_SOURCE[0]}")/env.sh"

terminal_dir="$1"
project_path="$2"
mode="$3"
prompt="${4:-}"

last_session_file="$terminal_dir/.codex/last_session.json"

resume_id=""
if [ -f "$last_session_file" ]; then
    resume_id=$(python3 -c "import json,sys; \
print(json.load(open(sys.argv[1])).get('session_id',''))" \
        "$last_session_file" 2>/dev/null || true)
fi

_capture_session_id() {
    # Best-effort post-cycle: scan ~/.codex/sessions/ for the most recent
    # rollout with cwd matching $terminal_dir, write
    # $terminal_dir/.codex/last_session.json (Appendix C). Silent no-op
    # if no match. Always returns 0 — never blocks the launcher.
    local capture="$(dirname "${BASH_SOURCE[0]}")/codex_session_capture.py"
    if [ -f "$capture" ]; then
        python3 "$capture" "$terminal_dir" \
            "${SENTINEL_PROJECT_ID:-${mode}}" "$mode" 2>/dev/null || true
    fi
}

if [ -n "$resume_id" ] && [ -n "$prompt" ]; then
    # Cycle 2+: resume. resume does not accept -C, so cd first.
    cd "$terminal_dir"
    codex exec resume \
        --skip-git-repo-check \
        --dangerously-bypass-approvals-and-sandbox \
        "$resume_id" \
        "$prompt"
    rc=$?
    _capture_session_id
    exit $rc
elif [ -n "$prompt" ]; then
    # Cycle 1: fresh exec — capture session_id afterwards so the next
    # cycle can resume.
    codex exec \
        -C "$terminal_dir" \
        --add-dir "$project_path" \
        --skip-git-repo-check \
        --dangerously-bypass-approvals-and-sandbox \
        "$prompt"
    rc=$?
    _capture_session_id
    exit $rc
else
    # Interactive: no prompt. We use fresh TUI (`codex`) so the
    # session is wired to the right cwd / writable scope. (Future
    # phase could use interactive `codex resume -C ... --add-dir ...`
    # to continue the most recent matching session.)
    # IMPORTANT: do NOT exec — we need the capture step to run after
    # the TUI exits so auto-consume resumes the just-ended human-visible
    # session rather than the prior one-shot exec session.
    codex \
        -C "$terminal_dir" \
        --add-dir "$project_path" \
        --dangerously-bypass-approvals-and-sandbox
    rc=$?
    _capture_session_id
    exit $rc
fi
