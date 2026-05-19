#!/usr/bin/env python3
"""Codex command-hook → Sentinel daemon bridge.

Reads Codex hook JSON from stdin, translates to Sentinel's HTTP-hook request
schema, and POSTs to the local daemon with `Authorization: Bearer <token>`.

The bridge MUST NEVER block the Codex harness. Every error path returns 0.

Codex stdin schema (verified against openai/codex rust-v0.128.0
@ codex-rs/hooks/src/schema.rs):

  UserPromptSubmit:
    session_id, turn_id, transcript_path, cwd, hook_event_name,
    model, permission_mode, prompt
  PreToolUse:
    session_id, turn_id, transcript_path, cwd, hook_event_name,
    model, permission_mode, tool_name, tool_input, tool_use_id
  PostToolUse:
    session_id, turn_id, transcript_path, cwd, hook_event_name,
    model, permission_mode, tool_name, tool_input, tool_response,
    tool_use_id
  Stop:
    session_id, turn_id, transcript_path, cwd, hook_event_name,
    model, permission_mode, stop_hook_active, last_assistant_message

Sentinel target endpoints (UserPromptRequest / Pre/PostToolRequest /
StopRequest at models.py:103-126) need session_id, cwd, plus event-specific
fields. Codex extras (turn_id, model, permission_mode, tool_use_id,
stop_hook_active, last_assistant_message) are dropped.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import sys
from pathlib import Path
from typing import Optional


# Resolve env at import — same defaults as config.py for codex harness.
def _state_dir() -> Path:
    explicit = os.environ.get("SENTINEL_STATE_DIR")
    if explicit:
        return Path(explicit)
    harness = os.environ.get("SENTINEL_HARNESS", "claude")
    if harness == "codex":
        return Path.home() / ".codex" / "state" / "sentinel"
    return Path.home() / ".claude" / "state" / "sentinel"


def _port() -> int:
    explicit = os.environ.get("SENTINEL_PORT")
    if explicit:
        return int(explicit)
    return 9101 if os.environ.get("SENTINEL_HARNESS") == "codex" else 9100


STATE_DIR = _state_dir()
PORT = _port()


def _read_token() -> str:
    """Read daemon-token; return empty string if unavailable. Never raise."""
    try:
        token_path = STATE_DIR / "daemon-token"
        if token_path.exists():
            return token_path.read_text().strip()
    except OSError:
        pass
    return ""


# Codex hook_event_name → Sentinel endpoint suffix.
# Events without a Sentinel target (PermissionRequest, SessionStart) drop silently.
EVENT_TO_ENDPOINT = {
    "UserPromptSubmit": "user_prompt",
    "PreToolUse":       "pre_tool",
    "PostToolUse":      "post_tool",
    "Stop":             "stop",
}


def _coerce_summary(value) -> str:
    """tool_response is JSON Value (dict/list/str/...); Sentinel wants str."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _coerce_optional_str(value) -> str:
    """Codex NullableString may be None; Sentinel wants str."""
    if value is None:
        return ""
    return str(value)


def translate(payload: dict) -> Optional[tuple[str, dict]]:
    """Translate Codex hook stdin payload to (endpoint_suffix, request_body).

    Returns None for events that have no Sentinel mapping (e.g. PermissionRequest).
    """
    event = payload.get("hook_event_name", "")
    endpoint = EVENT_TO_ENDPOINT.get(event)
    if endpoint is None:
        return None

    base = {
        "session_id": payload.get("session_id", ""),
        "cwd": payload.get("cwd", ""),
    }

    if event == "UserPromptSubmit":
        return endpoint, {**base, "prompt": payload.get("prompt", "")}
    if event == "PreToolUse":
        return endpoint, {
            **base,
            "tool_name": payload.get("tool_name", ""),
            "tool_input": payload.get("tool_input", {}),
        }
    if event == "PostToolUse":
        return endpoint, {
            **base,
            "tool_name": payload.get("tool_name", ""),
            "tool_input": payload.get("tool_input", {}),
            "tool_output_summary": _coerce_summary(payload.get("tool_response")),
        }
    if event == "Stop":
        return endpoint, {
            **base,
            "transcript_path": _coerce_optional_str(payload.get("transcript_path")),
        }

    # Unreachable given EVENT_TO_ENDPOINT membership above, but defensive.
    return None


def _log_failure(endpoint: str, body: dict, error: str) -> None:
    """Append error to codex_bridge_errors.jsonl. Best-effort only."""
    try:
        log = STATE_DIR / "codex_bridge_errors.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "endpoint": endpoint,
            "error": error,
            "body_preview": json.dumps(body, ensure_ascii=False)[:200],
        }
        with log.open("a") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def post(endpoint: str, body: dict) -> int:
    """POST to daemon via http.client (loopback-only). Always returns 0."""
    token = _read_token()
    # Hardcoded loopback host + literal scheme; only PORT and endpoint vary.
    # endpoint comes from a closed enum (EVENT_TO_ENDPOINT). No SSRF surface.
    path = f"/hook/{endpoint}"
    payload = json.dumps(body).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
    }
    # 2s leaves headroom under the smallest hook timeout (PostToolUse=3s)
    # so the daemon never kills the bridge mid-flight; the bridge's own
    # timeout always trips first, with a clean error logged.
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=2)
    try:
        conn.request("POST", path, body=payload, headers=headers)
        resp = conn.getresponse()
        # v0: bridge is telemetry-only. We drain the response body so the
        # connection closes cleanly but DO NOT translate Sentinel's reply
        # (e.g. /hook/pre_tool's PreToolUse decision / additionalContext from
        # daemon_hooks.py) into Codex's hook-output protocol. That mapping is
        # v1+ work — until then, Codex pre-tool is observe-only, not
        # intervene-capable.
        _ = resp.read()
    except (OSError, socket.error, http.client.HTTPException) as e:
        _log_failure(endpoint, body, str(e))
    finally:
        try:
            conn.close()
        except OSError:
            pass
    return 0


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        # Malformed stdin — never block Codex.
        return 0
    if not isinstance(payload, dict):
        return 0
    result = translate(payload)
    if result is None:
        return 0
    endpoint, body = result
    return post(endpoint, body)


if __name__ == "__main__":
    sys.exit(main())
