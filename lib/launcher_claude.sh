#!/bin/bash
# launcher_claude.sh — start a Claude Code session for a Sentinel mode terminal.
#
# Args:
#   $1  terminal_dir  per-terminal isolated working dir (has CLAUDE.md, .claude/)
#   $2  project_path  watched project path (becomes Claude's --add-dir scope)
#   $3  mode          mode name (e.g. arch_sentinel) — informational
#   $4  prompt        optional first prompt; if set, launches headless one-shot;
#                     if absent, launches interactive
#
# This is the start-session launcher. Auto-consume continuation uses
# `claude --continue -p` and lives in lib/auto_consume.sh.
set -e

# shellcheck source=env.sh
source "$(dirname "${BASH_SOURCE[0]}")/env.sh"

terminal_dir="$1"
project_path="$2"
mode="$3"
prompt="${4:-}"

cd "$terminal_dir"

if [ -n "$prompt" ]; then
    exec claude --dangerously-skip-permissions --add-dir "$project_path" -p "$prompt"
else
    exec claude --dangerously-skip-permissions --add-dir "$project_path"
fi
