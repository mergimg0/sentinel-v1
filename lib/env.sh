#!/bin/bash
# Sentinel shared environment — sourced by every shell script that touches state.
#
# Phase 1 (path centralization): defaults match today's Claude behavior; the
# SENTINEL_HARNESS dispatch arms the codex case for Phase 2 but does not yet
# rely on it for routing logic.
#
# Idempotent: safe to source multiple times. Variables already set in the
# environment are preserved (`:=` assignment).

: "${SENTINEL_HARNESS:=claude}"

case "$SENTINEL_HARNESS" in
  claude)
    : "${SENTINEL_STATE_DIR:=$HOME/.claude/state/sentinel}"
    : "${SENTINEL_PORT:=9100}"
    ;;
  codex)
    : "${SENTINEL_STATE_DIR:=$HOME/.codex/state/sentinel}"
    : "${SENTINEL_PORT:=9101}"
    ;;
  *)
    echo "Sentinel: unknown SENTINEL_HARNESS='$SENTINEL_HARNESS' (expected claude|codex)" >&2
    exit 1
    ;;
esac

: "${SENTINEL_HOME_DIR:=$HOME/.claude/sentinel}"

export SENTINEL_HARNESS
export SENTINEL_STATE_DIR
export SENTINEL_PORT
export SENTINEL_HOME_DIR

# Back-compat names used by existing scripts. Phase 5+ may consolidate these
# into SENTINEL_*-prefixed names; for now they are the contract every shell
# script in this repo expects.
STATE_DIR="$SENTINEL_STATE_DIR"
SENTINEL_HOME="$SENTINEL_HOME_DIR"
export STATE_DIR
export SENTINEL_HOME
