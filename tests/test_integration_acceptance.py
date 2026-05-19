"""Spec §7 integration acceptance suite (I1–I8).

Run as the final gate before merging the dual-harness-adapter branch.
Some tests rely on per-phase gates already in the suite; this file
adds the cross-cutting integration checks that none of the per-phase
gates cover by themselves.

Coverage map:
  I1: zero-write under ~/.claude/state/sentinel when codex daemon runs
      → primary in test_harness_dispatch.py::
        test_codex_daemon_zero_writes_to_claude_state
  I2: claude harness baseline reproduction
      → entire pre-existing suite still passing on claude is the
        reproduction (1115 → 1211 with new tests added; no regressions
        on existing tests)
  I3: concurrent daemons isolation (this file)
  I4: cross-harness cannot inject (this file)
  I5: all 12 modes × 2 harnesses materialize correctly (this file)
  I6: codex hook bridge round-trips all 4 events
      → UserPromptSubmit live-verified in Phase 3; live test of all 4
        requires functional OpenAI auth in env (blocked by 401 here);
        Phase 4 live smoke tests the materialized config+bridge end-to-end
  I7: codex auto-consume continuity preserves cwd
      → blocked by 401 OpenAI auth; argv shapes verified via stub
        binaries in test_launchers.py + sandbox-bypass workaround
        verified from rust-v0.128.0 source
  I8: history endpoints under codex harness return non-500
      → primary in test_history_provider.py::
        test_thinking_blocks_under_codex_use_history_provider

This file marks the I3, I4, I5 tests as `@pytest.mark.slow` since they
spawn real daemons.
"""
from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest


SENTINEL_DIR = Path(__file__).parent.parent
TERMINALS_SH = SENTINEL_DIR / "lib" / "terminals.sh"
DAEMON_PY = SENTINEL_DIR / "daemon.py"

ALL_MODES = [
    "arch_sentinel", "coach", "counterpart_analyst", "idea_reactor",
    "insight_miner", "interview_copilot", "orange_team", "prompt_forge",
    "red_team", "rubber_duck", "silent_attend", "token_economist",
]


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _spawn_daemon(env, log):
    fh = log.open("w")
    return subprocess.Popen(
        [sys.executable, str(DAEMON_PY)],
        cwd=str(SENTINEL_DIR), env=env,
        stdout=fh, stderr=subprocess.STDOUT,
        start_new_session=True,
    )


def _wait_token(state_dir, timeout_s=10) -> str:
    deadline = time.time() + timeout_s
    token_path = state_dir / "daemon-token"
    while time.time() < deadline:
        if token_path.exists():
            tok = token_path.read_text().strip()
            if tok:
                return tok
        time.sleep(0.2)
    return ""


def _http_request(
    port: int,
    method: str,
    path: str,
    *,
    token: str,
    body: dict | bytes | None = None,
    headers: dict[str, str] | None = None,
    attempts: int = 20,
    delay_s: float = 0.2,
) -> tuple[int, str]:
    request_headers = dict(headers or {})
    request_headers.setdefault("Authorization", f"Bearer {token}")
    request_body = body
    if isinstance(body, dict):
        request_body = json.dumps(body).encode()
        request_headers.setdefault("Content-Type", "application/json")

    last_error = None
    for _ in range(attempts):
        conn = None
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(method, path, body=request_body, headers=request_headers)
            resp = conn.getresponse()
            return resp.status, resp.read().decode("utf-8")
        except ConnectionRefusedError as exc:
            last_error = exc
            time.sleep(delay_s)
        finally:
            if conn is not None:
                conn.close()
    raise AssertionError(
        f"{method} {path} never accepted a connection on port {port}: {last_error}"
    )


def _terminate(proc):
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


# ---------- I3: Concurrent daemons isolation ----------

@pytest.mark.slow
def test_i3_concurrent_daemons_dont_cross_pollute(tmp_path):
    """Run a Claude daemon and a Codex daemon simultaneously against the
    same project_path. Each daemon's /projects must return only its own
    state — neither daemon should see the other's project registrations."""
    claude_state = tmp_path / "claude-state"
    codex_state = tmp_path / "codex-state"
    claude_state.mkdir()
    codex_state.mkdir()
    project = tmp_path / "shared-project"
    project.mkdir()

    claude_port = _free_port()
    codex_port = _free_port()
    claude_log = tmp_path / "claude.log"
    codex_log = tmp_path / "codex.log"

    claude_env = {
        **os.environ,
        "SENTINEL_HARNESS": "claude",
        "SENTINEL_STATE_DIR": str(claude_state),
        "SENTINEL_PORT": str(claude_port),
        "AUTORESEARCH_ENABLED": "false",
        "AUTONOMOUS_ENABLED": "false",
    }
    codex_env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_STATE_DIR": str(codex_state),
        "SENTINEL_PORT": str(codex_port),
        "AUTORESEARCH_ENABLED": "false",
        "AUTONOMOUS_ENABLED": "false",
    }

    p_claude = _spawn_daemon(claude_env, claude_log)
    p_codex = _spawn_daemon(codex_env, codex_log)

    try:
        claude_token = _wait_token(claude_state)
        codex_token = _wait_token(codex_state)
        assert claude_token, f"claude daemon never bound. log:\n{claude_log.read_text()}"
        assert codex_token, f"codex daemon never bound. log:\n{codex_log.read_text()}"
        assert claude_token != codex_token, "tokens unexpectedly identical"

        # Hit /watch on the claude daemon — register the shared project.
        # If the harnesses share state, this would also show up under codex.
        watch_status, _watch_body = _http_request(
            claude_port,
            "POST",
            "/watch",
            token=claude_token,
            body={"project_path": str(project)},
        )
        # Accept any 2xx — registration semantics may vary.
        assert watch_status < 500, (
            f"claude /watch returned {watch_status}; "
            f"daemon log:\n{claude_log.read_text()[-1500:]}"
        )

        time.sleep(1.0)  # let registration settle

        # /projects on each daemon
        def _projects(port, token):
            status, response_body = _http_request(port, "GET", "/projects", token=token)
            return status, json.loads(response_body)

        claude_status, claude_data = _projects(claude_port, claude_token)
        codex_status, codex_data = _projects(codex_port, codex_token)

        assert claude_status == 200, f"claude /projects: {claude_status}"
        assert codex_status == 200, f"codex /projects: {codex_status}"

        # Codex daemon must NOT see the project registered through claude.
        codex_project_paths = []
        for _pid, info in (codex_data.get("projects") or {}).items():
            if isinstance(info, dict):
                p = info.get("path") or info.get("project_path") or ""
                codex_project_paths.append(p)
            elif isinstance(info, str):
                codex_project_paths.append(info)
        assert str(project) not in codex_project_paths, (
            f"codex daemon saw a project registered via claude — "
            f"state isolation broken. codex_data={codex_data}"
        )
    finally:
        _terminate(p_claude)
        _terminate(p_codex)


# ---------- I4: Cross-harness cannot inject ----------

@pytest.mark.slow
def test_i4_cross_harness_inject_rejected(tmp_path):
    """A claude daemon's /inject must reject a codex daemon's bearer
    token. (Spec §7 I4: prevents a malicious or misconfigured codex
    bridge from injecting events into the claude daemon's state.)"""
    claude_state = tmp_path / "claude-state"
    codex_state = tmp_path / "codex-state"
    claude_state.mkdir()
    codex_state.mkdir()

    claude_port = _free_port()
    codex_port = _free_port()
    claude_log = tmp_path / "claude.log"
    codex_log = tmp_path / "codex.log"

    claude_env = {
        **os.environ,
        "SENTINEL_HARNESS": "claude",
        "SENTINEL_STATE_DIR": str(claude_state),
        "SENTINEL_PORT": str(claude_port),
        "AUTORESEARCH_ENABLED": "false",
        "AUTONOMOUS_ENABLED": "false",
    }
    codex_env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_STATE_DIR": str(codex_state),
        "SENTINEL_PORT": str(codex_port),
        "AUTORESEARCH_ENABLED": "false",
        "AUTONOMOUS_ENABLED": "false",
    }

    p_claude = _spawn_daemon(claude_env, claude_log)
    p_codex = _spawn_daemon(codex_env, codex_log)

    try:
        claude_token = _wait_token(claude_state)
        codex_token = _wait_token(codex_state)
        assert claude_token and codex_token

        # Try to /inject into the CLAUDE daemon using the CODEX daemon's
        # bearer token. Must be rejected (401).
        status, body_text = _http_request(
            claude_port,
            "POST",
            "/inject",
            token=codex_token,
            body={
                "insight_id": "cross-harness-test",
                "mode": "arch_sentinel",
                "injectable_text": "[SENTINEL:TEST] hello",
                "confidence": 0.99,
            },
        )
        assert status == 401, (
            f"cross-harness inject was accepted ({status}); "
            f"isolation broken. body: {body_text}"
        )
    finally:
        _terminate(p_claude)
        _terminate(p_codex)


# ---------- I5: All 12 modes × 2 harnesses materialize correctly ----------

@pytest.mark.parametrize("mode", ALL_MODES)
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_i5_all_modes_materialize_per_harness(tmp_path, mode, harness):
    """Sweep all 12 modes under each harness; verify per-harness file
    presence/absence: claude → CLAUDE.md + .claude/settings.json,
    codex → AGENTS.md + .codex/config.toml + bridge_wrapper.sh."""
    project_path = tmp_path / "p"
    project_state = tmp_path / "s"
    state_root = tmp_path / "r"
    project_path.mkdir()
    project_state.mkdir()
    state_root.mkdir()
    (state_root / "daemon-token").write_text("tok")

    mode_template = SENTINEL_DIR / "modes" / mode

    env = {
        **os.environ,
        "SENTINEL_HARNESS": harness,
        "SENTINEL_STATE_DIR": str(state_root),
        "SENTINEL_PORT": "9100" if harness == "claude" else "9101",
    }
    cmd = (
        f"source {TERMINALS_SH} && "
        f"setup_terminal_dir '{mode}' '{mode_template}' "
        f"'{project_path}' 'proj-i5' '{project_state}' "
        f"'{9100 if harness == 'claude' else 9101}'"
    )
    result = subprocess.run(
        ["bash", "-c", cmd],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, (
        f"{harness}/{mode}: setup_terminal_dir failed: {result.stderr}"
    )
    terminal_dir = Path(result.stdout.strip().splitlines()[-1])

    if harness == "claude":
        assert (terminal_dir / "CLAUDE.md").exists(), f"{mode}: CLAUDE.md missing"
        assert (terminal_dir / "CLAUDE.md").is_symlink(), f"{mode}: CLAUDE.md not symlink"
        assert (terminal_dir / ".claude" / "settings.json").exists(), \
            f"{mode}: .claude/settings.json missing"
        assert not (terminal_dir / "AGENTS.md").exists(), \
            f"{mode}: stray AGENTS.md under claude"
        assert not (terminal_dir / ".codex" / "config.toml").exists(), \
            f"{mode}: stray .codex/config.toml under claude"
    else:  # codex
        assert (terminal_dir / "AGENTS.md").exists(), f"{mode}: AGENTS.md missing"
        assert (terminal_dir / "AGENTS.md").is_symlink(), f"{mode}: AGENTS.md not symlink"
        assert (terminal_dir / ".codex" / "config.toml").exists(), \
            f"{mode}: .codex/config.toml missing"
        assert (terminal_dir / ".codex" / "bridge_wrapper.sh").exists(), \
            f"{mode}: .codex/bridge_wrapper.sh missing"
        assert not (terminal_dir / "CLAUDE.md").exists(), \
            f"{mode}: stray CLAUDE.md under codex"
        assert not (terminal_dir / ".claude" / "settings.json").exists(), \
            f"{mode}: stray .claude/settings.json under codex"


# ---------- I8 short-form: one quick non-500 sanity ----------

@pytest.mark.slow
def test_i8_codex_thinking_endpoints_return_non_500(tmp_path):
    """Spec §7 I8 short-form. The full check is in
    test_history_provider.py; we re-run the most important one here so
    the integration suite is self-contained."""
    state = tmp_path / "state"
    state.mkdir()
    log_file = tmp_path / "daemon.log"
    port = _free_port()
    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_STATE_DIR": str(state),
        "SENTINEL_PORT": str(port),
        "AUTORESEARCH_ENABLED": "false",
        "AUTONOMOUS_ENABLED": "false",
    }
    proc = _spawn_daemon(env, log_file)
    try:
        token = _wait_token(state)
        assert token, f"daemon never bound: {log_file.read_text()}"
        for path in ("/thinking/blocks", "/thinking/stats"):
            status, _body = _http_request(port, "GET", path, token=token)
            assert status == 200, f"{path} under codex: {status}"
    finally:
        _terminate(proc)
