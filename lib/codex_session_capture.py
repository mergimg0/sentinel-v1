#!/usr/bin/env python3
"""Codex session-id capture helper.

Scans ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl files (newest first),
finds the most recent session_meta line whose `cwd` matches the given
terminal_dir, and writes that session_id into
$terminal_dir/.codex/last_session.json (per spec Appendix C).

Best-effort: silent no-op if no rollout matches. Never fails noisily.

Args:
  argv[1]  terminal_dir  absolute path to terminal_dir; matched against
                         session_meta.cwd
  argv[2]  project_id    Sentinel project id (string; embedded in
                         continuity file for cross-reference)
  argv[3]  mode          mode name (string; embedded in continuity file)

Spec Appendix C schema:
  {
    "session_id": "<UUID from session_meta.id>",
    "project_id": "<argv[2]>",
    "mode":       "<argv[3]>",
    "cwd":        "<absolute path of terminal_dir>",
    "updated_at": "<ISO-8601 UTC timestamp>"
  }
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


def _codex_sessions_root() -> Path:
    return Path(os.environ.get("HOME", "")) / ".codex" / "sessions"


def _scan_rollouts_for_cwd(target_cwd: str) -> str:
    """Walk recent rollout-*.jsonl files newest-first; return matching id."""
    root = _codex_sessions_root()
    if not root.exists():
        return ""

    rollouts: list[Path] = []
    for path in root.rglob("rollout-*.jsonl"):
        try:
            rollouts.append(path)
        except OSError:
            continue

    rollouts.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)

    target = os.path.realpath(target_cwd)

    for path in rollouts:
        try:
            with path.open() as f:
                first_line = f.readline()
            if not first_line:
                continue
            meta = json.loads(first_line)
        except (OSError, json.JSONDecodeError):
            continue

        # Codex 0.128.0 wraps session_meta under `payload`:
        #   {"timestamp": ..., "type": "session_meta",
        #    "payload": {"id": "<uuid>", "cwd": "<path>", ...}}
        # Older / future shapes may keep these at the top level. Try
        # both, preferring nested.
        payload = meta.get("payload") if isinstance(meta.get("payload"), dict) else {}
        cwd = payload.get("cwd") or meta.get("cwd") or ""
        if not cwd:
            continue
        if os.path.realpath(cwd) == target:
            sid = payload.get("id") or meta.get("id") or ""
            if sid:
                return sid

    return ""


def main() -> int:
    if len(sys.argv) < 4:
        return 0  # silent no-op on bad invocation

    terminal_dir = sys.argv[1]
    project_id = sys.argv[2]
    mode = sys.argv[3]

    sid = _scan_rollouts_for_cwd(terminal_dir)
    if not sid:
        return 0

    out_dir = Path(terminal_dir) / ".codex"
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return 0

    payload = {
        "session_id": sid,
        "project_id": project_id,
        "mode": mode,
        "cwd": str(Path(terminal_dir).resolve()),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        (out_dir / "last_session.json").write_text(
            json.dumps(payload, ensure_ascii=False) + "\n"
        )
    except OSError:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
