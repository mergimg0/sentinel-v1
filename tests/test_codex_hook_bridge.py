"""Phase 3 acceptance gate — Codex hook bridge.

Verifies that:
  1. Bridge translates Codex stdin schema to Sentinel's HTTP-hook request
     shape for each event (UserPromptSubmit, PreToolUse, PostToolUse, Stop).
  2. Authorization header uses `Bearer <token>`, not URL `?_token=...`.
  3. Codex-specific fields (turn_id, model, permission_mode, transcript_path,
     stop_hook_active) are dropped or stashed; only Sentinel-targeted fields
     are forwarded.
  4. tool_response (arbitrary JSON Value) is converted to a string for
     Sentinel's tool_output_summary field.
  5. Failure modes (missing token, daemon unreachable, malformed stdin,
     unknown event) result in exit 0 — the bridge MUST NEVER block the
     Codex harness on Sentinel issues.
  6. Live integration: bridge subprocess + local httpd round-trips a
     UserPromptSubmit payload end-to-end with a Bearer header that matches
     the daemon-token file.

The Codex stdin schema is verified against openai/codex rust-v0.128.0 at
`codex-rs/hooks/src/schema.rs` — fields are emitted with snake_case.
"""
from __future__ import annotations

import http.server
import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest


SENTINEL_DIR = Path(__file__).parent.parent
BRIDGE_PY = SENTINEL_DIR / "codex_hook_bridge.py"

# Make the bridge module importable for unit tests.
sys.path.insert(0, str(SENTINEL_DIR))


# ---------- Helpers ----------

def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _CapturingHandler(http.server.BaseHTTPRequestHandler):
    """A minimal HTTP handler that captures the last request for inspection."""

    captured: dict = {}

    def do_POST(self):  # noqa: N802 (BaseHTTPRequestHandler API)
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        type(self).captured = {
            "path": self.path,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "body": body.decode("utf-8"),
        }
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def log_message(self, *_args, **_kwargs):
        # Silence stderr access logs in test output.
        pass


@pytest.fixture
def mock_daemon():
    """Start a tiny captured-request HTTP server on a free port."""
    port = _free_port()
    handler_cls = type("H", (_CapturingHandler,), {"captured": {}})
    server = http.server.HTTPServer(("127.0.0.1", port), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    yield {"port": port, "handler": handler_cls, "server": server}

    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


# ---------- Unit: translation tables (call bridge module directly) ----------

def test_translate_user_prompt_submit():
    import codex_hook_bridge as bridge

    payload = {
        "session_id": "sess-1",
        "turn_id": "turn-7",
        "transcript_path": "/tmp/codex/sessions/2026/05/05/rollout-x.jsonl",
        "cwd": "/tmp/proj",
        "hook_event_name": "UserPromptSubmit",
        "model": "gpt-5.5",
        "permission_mode": "danger",
        "prompt": "hello",
    }
    endpoint, body = bridge.translate(payload)
    assert endpoint == "user_prompt"
    assert body == {
        "session_id": "sess-1",
        "cwd": "/tmp/proj",
        "prompt": "hello",
    }


def test_translate_pre_tool_use():
    import codex_hook_bridge as bridge

    payload = {
        "session_id": "sess-2",
        "turn_id": "t",
        "transcript_path": None,
        "cwd": "/p",
        "hook_event_name": "PreToolUse",
        "model": "gpt-5.5",
        "permission_mode": "auto",
        "tool_name": "shell",
        "tool_input": {"command": ["ls"]},
        "tool_use_id": "tu-1",
    }
    endpoint, body = bridge.translate(payload)
    assert endpoint == "pre_tool"
    assert body == {
        "session_id": "sess-2",
        "cwd": "/p",
        "tool_name": "shell",
        "tool_input": {"command": ["ls"]},
    }


def test_translate_post_tool_use_response_dict_to_string():
    import codex_hook_bridge as bridge

    payload = {
        "session_id": "sess-3",
        "turn_id": "t",
        "transcript_path": "/x",
        "cwd": "/p",
        "hook_event_name": "PostToolUse",
        "model": "gpt-5.5",
        "permission_mode": "auto",
        "tool_name": "shell",
        "tool_input": {"command": ["echo", "hi"]},
        "tool_response": {"output": "hi\n", "exit_code": 0},
        "tool_use_id": "tu-2",
    }
    endpoint, body = bridge.translate(payload)
    assert endpoint == "post_tool"
    assert body["session_id"] == "sess-3"
    assert body["cwd"] == "/p"
    assert body["tool_name"] == "shell"
    assert body["tool_input"] == {"command": ["echo", "hi"]}
    # Codex tool_response is a JSON Value; Sentinel's tool_output_summary is a string.
    assert isinstance(body["tool_output_summary"], str)
    assert "hi" in body["tool_output_summary"]
    assert "exit_code" in body["tool_output_summary"]


def test_translate_post_tool_use_response_string_passthrough():
    import codex_hook_bridge as bridge

    payload = {
        "session_id": "s",
        "turn_id": "t",
        "transcript_path": None,
        "cwd": "/p",
        "hook_event_name": "PostToolUse",
        "model": "m",
        "permission_mode": "auto",
        "tool_name": "shell",
        "tool_input": {},
        "tool_response": "raw string output",
        "tool_use_id": "tu",
    }
    endpoint, body = bridge.translate(payload)
    assert body["tool_output_summary"] == "raw string output"


def test_translate_stop():
    import codex_hook_bridge as bridge

    payload = {
        "session_id": "sess-4",
        "turn_id": "t",
        "transcript_path": "/tmp/codex/sessions/x.jsonl",
        "cwd": "/p",
        "hook_event_name": "Stop",
        "model": "m",
        "permission_mode": "auto",
        "stop_hook_active": False,
        "last_assistant_message": "done",
    }
    endpoint, body = bridge.translate(payload)
    assert endpoint == "stop"
    assert body == {
        "session_id": "sess-4",
        "cwd": "/p",
        "transcript_path": "/tmp/codex/sessions/x.jsonl",
    }


def test_translate_stop_handles_null_transcript_path():
    """Codex's NullableString may serialize as null; bridge must coerce to ''."""
    import codex_hook_bridge as bridge

    payload = {
        "session_id": "s",
        "turn_id": "t",
        "transcript_path": None,
        "cwd": "/p",
        "hook_event_name": "Stop",
        "model": "m",
        "permission_mode": "auto",
        "stop_hook_active": False,
        "last_assistant_message": None,
    }
    _, body = bridge.translate(payload)
    assert body["transcript_path"] == ""


def test_translate_unknown_event_returns_none():
    import codex_hook_bridge as bridge

    payload = {"hook_event_name": "PermissionRequest", "session_id": "s", "cwd": "/p"}
    result = bridge.translate(payload)
    assert result is None  # bridge silently drops events without a Sentinel target


# ---------- Unit: never-block invariants ----------

def test_main_returns_zero_on_malformed_stdin(monkeypatch):
    """Bridge MUST exit 0 even on garbage stdin — never block Codex."""
    import codex_hook_bridge as bridge

    monkeypatch.setattr("sys.stdin", _StringIO("not-json{{{"))
    rc = bridge.main()
    assert rc == 0


def test_main_returns_zero_on_unknown_event(monkeypatch):
    import codex_hook_bridge as bridge

    monkeypatch.setattr(
        "sys.stdin",
        _StringIO(json.dumps({
            "hook_event_name": "PermissionRequest",
            "session_id": "s",
            "cwd": "/p",
        })),
    )
    rc = bridge.main()
    assert rc == 0


def test_main_returns_zero_on_daemon_unreachable(monkeypatch, tmp_path):
    """If daemon is down, bridge logs but exits 0."""
    import codex_hook_bridge as bridge

    state = tmp_path / "state"
    state.mkdir()
    (state / "daemon-token").write_text("test-token")

    # Point bridge at an unused port — connection refused
    monkeypatch.setenv("SENTINEL_STATE_DIR", str(state))
    monkeypatch.setenv("SENTINEL_PORT", str(_free_port()))

    # Reload bridge so it re-resolves env-driven module-level constants
    import importlib
    importlib.reload(bridge)

    monkeypatch.setattr(
        "sys.stdin",
        _StringIO(json.dumps({
            "hook_event_name": "UserPromptSubmit",
            "session_id": "s",
            "cwd": "/p",
            "prompt": "hi",
            "turn_id": "t",
            "transcript_path": None,
            "model": "m",
            "permission_mode": "auto",
        })),
    )
    rc = bridge.main()
    assert rc == 0

    # Failure should be logged
    err_log = state / "codex_bridge_errors.jsonl"
    assert err_log.exists(), "bridge should log connection errors to codex_bridge_errors.jsonl"


# ---------- Integration: bridge subprocess → mock daemon ----------

def test_bridge_subprocess_round_trip_user_prompt(mock_daemon, tmp_path):
    """End-to-end: bridge subprocess reads stdin, POSTs to mock daemon
    with `Authorization: Bearer <token>` matching the token file."""
    state = tmp_path / "state"
    state.mkdir()
    (state / "daemon-token").write_text("super-secret-token")

    payload = {
        "session_id": "sess-int",
        "turn_id": "t",
        "transcript_path": None,
        "cwd": "/some/path",
        "hook_event_name": "UserPromptSubmit",
        "model": "gpt-5.5",
        "permission_mode": "auto",
        "prompt": "live test",
    }

    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_STATE_DIR": str(state),
        "SENTINEL_PORT": str(mock_daemon["port"]),
    }

    proc = subprocess.run(
        [sys.executable, str(BRIDGE_PY)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )

    assert proc.returncode == 0, (
        f"bridge subprocess exited {proc.returncode}\n"
        f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    )

    captured = mock_daemon["handler"].captured
    assert captured, "mock daemon received no request"
    assert captured["path"] == "/hook/user_prompt"
    assert captured["headers"]["authorization"] == "Bearer super-secret-token", (
        f"auth header mismatch: {captured['headers'].get('authorization')!r}"
    )
    assert "?_token=" not in captured["path"], (
        "bridge must NOT use URL-token pattern (Claude's HTTP-hook constraint); "
        "Codex command-hook must use Authorization: Bearer header"
    )
    body = json.loads(captured["body"])
    assert body == {
        "session_id": "sess-int",
        "cwd": "/some/path",
        "prompt": "live test",
    }


def test_daemon_accepts_bearer_on_hook_path(tmp_path):
    """The daemon's auth middleware must accept `Authorization: Bearer <token>`
    on /hook/* paths (Phase 3 contract for the Codex bridge).

    Spawn the real Sentinel daemon under codex harness; POST to /hook/user_prompt
    with only a Bearer header (no `?_token=`); assert 200, not 401.
    """
    import http.client
    import signal
    import time

    state = tmp_path / "state"
    state.mkdir()
    port = _free_port()

    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_STATE_DIR": str(state),
        "SENTINEL_PORT": str(port),
        "AUTORESEARCH_ENABLED": "false",
        "AUTONOMOUS_ENABLED": "false",
    }

    log_file = tmp_path / "daemon.log"
    fh = log_file.open("w")
    proc = subprocess.Popen(
        [sys.executable, str(SENTINEL_DIR / "daemon.py")],
        cwd=str(SENTINEL_DIR),
        env=env,
        stdout=fh,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        # Wait for daemon to bind and write token
        for _ in range(40):
            if (state / "daemon-token").exists():
                break
            time.sleep(0.25)
        time.sleep(1.0)
        token = (state / "daemon-token").read_text().strip()
        assert token, "daemon-token never written"

        # Bearer-only request — no ?_token=
        body = json.dumps({
            "session_id": "auth-test", "cwd": "/tmp",
            "prompt": "auth-bearer probe",
        }).encode()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/hook/user_prompt", body=body, headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        })
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 200, f"Bearer-only auth rejected: {resp.status}"

        # Wrong Bearer must be rejected
        conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn2.request("POST", "/hook/user_prompt", body=body, headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer wrong-token",
        })
        resp2 = conn2.getresponse()
        resp2.read()
        assert resp2.status == 401, f"wrong Bearer not rejected: {resp2.status}"
    finally:
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
        fh.close()


def test_bridge_subprocess_pre_tool_post_tool_stop(mock_daemon, tmp_path):
    """Sweep all four event types end-to-end through the bridge subprocess."""
    state = tmp_path / "state"
    state.mkdir()
    (state / "daemon-token").write_text("tok")

    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_STATE_DIR": str(state),
        "SENTINEL_PORT": str(mock_daemon["port"]),
    }

    cases = [
        (
            {
                "session_id": "s", "turn_id": "t", "transcript_path": None,
                "cwd": "/p", "hook_event_name": "PreToolUse",
                "model": "m", "permission_mode": "auto",
                "tool_name": "shell", "tool_input": {"command": ["ls"]},
                "tool_use_id": "tu",
            },
            "/hook/pre_tool",
        ),
        (
            {
                "session_id": "s", "turn_id": "t", "transcript_path": None,
                "cwd": "/p", "hook_event_name": "PostToolUse",
                "model": "m", "permission_mode": "auto",
                "tool_name": "shell", "tool_input": {"command": ["ls"]},
                "tool_response": {"output": "x"}, "tool_use_id": "tu",
            },
            "/hook/post_tool",
        ),
        (
            {
                "session_id": "s", "turn_id": "t",
                "transcript_path": "/tmp/x.jsonl",
                "cwd": "/p", "hook_event_name": "Stop",
                "model": "m", "permission_mode": "auto",
                "stop_hook_active": False, "last_assistant_message": None,
            },
            "/hook/stop",
        ),
    ]

    for payload, expected_path in cases:
        # reset captured for each run
        mock_daemon["handler"].captured = {}
        proc = subprocess.run(
            [sys.executable, str(BRIDGE_PY)],
            input=json.dumps(payload),
            capture_output=True, text=True, env=env, timeout=10,
        )
        assert proc.returncode == 0, f"{expected_path}: rc={proc.returncode}, stderr={proc.stderr}"
        captured = mock_daemon["handler"].captured
        assert captured.get("path") == expected_path, (
            f"expected {expected_path}, got {captured.get('path')}"
        )


# ---------- Helper: stdin stub ----------

class _StringIO:
    """Minimal stdin replacement that supports json.load(sys.stdin)."""

    def __init__(self, s: str):
        self._s = s
        self._pos = 0

    def read(self, n=-1):
        if n < 0:
            r = self._s[self._pos:]
            self._pos = len(self._s)
        else:
            r = self._s[self._pos:self._pos + n]
            self._pos += len(r)
        return r

    def readable(self):
        return True
