"""Phase 2 acceptance gate — SENTINEL_HARNESS dispatch.

Verifies that:
  1. config.HARNESS reflects SENTINEL_HARNESS env (default "claude").
  2. _default_state_dir() and _default_port() consult HARNESS.
  3. STATE_DIR / DAEMON_PORT fall back to harness-appropriate defaults
     when SENTINEL_STATE_DIR / SENTINEL_PORT are not set.
  4. HISTORY_AUTO_INGEST is gated off under codex harness.
  5. Invalid harness values are rejected at config-load time.
  6. Daemon subprocess started with SENTINEL_HARNESS=codex writes 0 bytes
     under ~/.claude/state/sentinel during a 5s startup window
     (the §7 I1 primary invariant test, scoped to a startup probe).
  7. Daemon startup log line contains harness/state/port triple.

Pre-implementation: every test fails for the right reason — config.HARNESS
doesn't exist, _default_* helpers don't exist, daemon doesn't log harness.
"""
from __future__ import annotations

import importlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest


SENTINEL_DIR = Path(__file__).parent.parent
DAEMON_PY = SENTINEL_DIR / "daemon.py"


def _snapshot_tree(root: Path) -> set[Path]:
    if not root.exists():
        return set()
    return set(root.rglob("*"))


def _reload_config_with_env(monkeypatch, **env):
    """Set env, reload config, return the module. Excludes any keys whose
    value is the sentinel string '<UNSET>'."""
    UNSET = "<UNSET>"
    for k, v in env.items():
        if v is UNSET:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, str(v))
    if "config" in sys.modules:
        importlib.reload(sys.modules["config"])
    else:
        import config  # noqa: F401
    return sys.modules["config"]


@pytest.fixture
def cleanup_config():
    """After each test, reload config with no env overrides so module state
    snaps back to defaults (so other test files in the suite see clean
    config)."""
    yield
    for var in (
        "SENTINEL_HARNESS", "SENTINEL_STATE_DIR", "SENTINEL_HOME_DIR",
        "SENTINEL_PORT", "CLAUDE_HISTORY_DIR",
    ):
        os.environ.pop(var, None)
    if "config" in sys.modules:
        importlib.reload(sys.modules["config"])


# ---- Unit: HARNESS defaults & overrides ----

def test_harness_defaults_to_claude(monkeypatch, cleanup_config):
    config = _reload_config_with_env(
        monkeypatch, SENTINEL_HARNESS="<UNSET>",
    )
    assert config.HARNESS == "claude", f"HARNESS={config.HARNESS!r}"


def test_harness_codex_override(monkeypatch, cleanup_config):
    config = _reload_config_with_env(monkeypatch, SENTINEL_HARNESS="codex")
    assert config.HARNESS == "codex", f"HARNESS={config.HARNESS!r}"


def test_invalid_harness_rejected(monkeypatch, cleanup_config):
    """config.py must raise on SENTINEL_HARNESS=anything-else at import time."""
    monkeypatch.setenv("SENTINEL_HARNESS", "gpt5")
    with pytest.raises((ValueError, RuntimeError)) as exc_info:
        if "config" in sys.modules:
            importlib.reload(sys.modules["config"])
        else:
            import config  # noqa: F401
    assert "gpt5" in str(exc_info.value) or "harness" in str(exc_info.value).lower()


# ---- Unit: harness-aware defaults ----

def test_default_state_dir_under_claude(monkeypatch, cleanup_config):
    config = _reload_config_with_env(
        monkeypatch,
        SENTINEL_HARNESS="claude",
        SENTINEL_STATE_DIR="<UNSET>",
    )
    assert Path(config.STATE_DIR) == Path.home() / ".claude" / "state" / "sentinel"


def test_default_state_dir_under_codex(monkeypatch, cleanup_config):
    config = _reload_config_with_env(
        monkeypatch,
        SENTINEL_HARNESS="codex",
        SENTINEL_STATE_DIR="<UNSET>",
    )
    assert Path(config.STATE_DIR) == Path.home() / ".codex" / "state" / "sentinel"


def test_default_port_under_claude(monkeypatch, cleanup_config):
    config = _reload_config_with_env(
        monkeypatch,
        SENTINEL_HARNESS="claude",
        SENTINEL_PORT="<UNSET>",
    )
    assert int(config.DAEMON_PORT) == 9100


def test_default_port_under_codex(monkeypatch, cleanup_config):
    config = _reload_config_with_env(
        monkeypatch,
        SENTINEL_HARNESS="codex",
        SENTINEL_PORT="<UNSET>",
    )
    assert int(config.DAEMON_PORT) == 9101


def test_explicit_port_env_overrides_harness_default(monkeypatch, cleanup_config):
    """SENTINEL_PORT explicit value beats _default_port()."""
    config = _reload_config_with_env(
        monkeypatch,
        SENTINEL_HARNESS="codex",
        SENTINEL_PORT="9999",
    )
    assert int(config.DAEMON_PORT) == 9999


def test_explicit_state_dir_overrides_harness_default(monkeypatch, cleanup_config, tmp_path):
    """SENTINEL_STATE_DIR explicit value beats _default_state_dir()."""
    config = _reload_config_with_env(
        monkeypatch,
        SENTINEL_HARNESS="codex",
        SENTINEL_STATE_DIR=str(tmp_path / "explicit"),
    )
    assert Path(config.STATE_DIR) == tmp_path / "explicit"


# ---- Unit: history auto-ingest gating ----

def test_history_auto_ingest_enabled_under_claude(monkeypatch, cleanup_config):
    config = _reload_config_with_env(monkeypatch, SENTINEL_HARNESS="claude")
    assert config.HISTORY_AUTO_INGEST is True


def test_history_auto_ingest_disabled_under_codex(monkeypatch, cleanup_config):
    """Codex harness must not auto-start the Claude transcript ingester."""
    config = _reload_config_with_env(monkeypatch, SENTINEL_HARNESS="codex")
    assert config.HISTORY_AUTO_INGEST is False


# ---- Subprocess: I1 primary invariant ----

@pytest.fixture
def codex_state_dir(tmp_path):
    """An isolated codex-like state dir for subprocess tests so we don't
    pollute the user's real ~/.codex/state/sentinel."""
    d = tmp_path / "codex-state"
    d.mkdir(parents=True)
    return d


def _spawn_daemon(env: dict, log_file: Path) -> subprocess.Popen:
    """Launch daemon.py as a subprocess, redirecting stdout/stderr to log_file."""
    fh = log_file.open("w")
    proc = subprocess.Popen(
        [sys.executable, str(DAEMON_PY)],
        cwd=str(SENTINEL_DIR),
        env=env,
        stdout=fh,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    return proc


def _terminate_daemon(proc: subprocess.Popen) -> None:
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
            proc.wait(timeout=5)


@pytest.mark.slow
def test_codex_daemon_zero_writes_to_claude_state(tmp_path, codex_state_dir):
    """§7 I1 primary invariant — startup probe scope.

    Spawn daemon with SENTINEL_HARNESS=codex + isolated SENTINEL_STATE_DIR.
    Snapshot ~/.claude/state/sentinel and ~/.claude/projects before/after a
    short startup window. Both must be unchanged.
    """
    real_state = Path.home() / ".claude" / "state" / "sentinel"
    real_history = Path.home() / ".claude" / "projects"

    pre_state = _snapshot_tree(real_state)
    pre_history = _snapshot_tree(real_history)

    log_file = tmp_path / "daemon.log"
    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_STATE_DIR": str(codex_state_dir),
        # SENTINEL_HOME_DIR intentionally NOT overridden — it's the codebase
        # home where modes/<mode>/data/calibration.json lives. Redirecting it
        # would make the daemon's calibration loader fail.
        "CLAUDE_HISTORY_DIR": str(tmp_path / "fake-history"),
        # Pick an unused port unlikely to collide with running daemons.
        "SENTINEL_PORT": "19101",
        # Disable autoresearch / autonomous loops to keep startup minimal.
        "AUTORESEARCH_ENABLED": "false",
        "AUTONOMOUS_ENABLED": "false",
    }

    proc = _spawn_daemon(env, log_file)
    try:
        # Wait for startup; lifespan creates token, pid, registry under STATE_DIR.
        time.sleep(6)
        # Process must still be running.
        assert proc.poll() is None, (
            f"Daemon exited early. Log:\n{log_file.read_text()}"
        )
    finally:
        _terminate_daemon(proc)

    post_state = _snapshot_tree(real_state)
    post_history = _snapshot_tree(real_history)
    new_state = post_state - pre_state
    new_history = post_history - pre_history

    log_text = log_file.read_text() if log_file.exists() else "<no log>"
    assert not new_state, (
        f"Codex daemon wrote {len(new_state)} files under real Claude state.\n"
        f"  new files: {list(new_state)[:10]}\n"
        f"  daemon log:\n{log_text[-2000:]}"
    )
    assert not new_history, (
        f"Codex daemon wrote {len(new_history)} files under ~/.claude/projects.\n"
        f"  new files: {list(new_history)[:10]}\n"
        f"  daemon log:\n{log_text[-2000:]}"
    )


@pytest.mark.slow
def test_daemon_startup_log_contains_harness_triple(tmp_path, codex_state_dir):
    """Daemon must emit `Sentinel harness=<h> state_dir=<d> port=<p>` on startup."""
    log_file = tmp_path / "daemon.log"
    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_STATE_DIR": str(codex_state_dir),
        # SENTINEL_HOME_DIR not overridden — codebase home where calibration.json lives
        "CLAUDE_HISTORY_DIR": str(tmp_path / "fake-history"),
        "SENTINEL_PORT": "19102",
        "AUTORESEARCH_ENABLED": "false",
        "AUTONOMOUS_ENABLED": "false",
    }

    proc = _spawn_daemon(env, log_file)
    try:
        time.sleep(6)
        assert proc.poll() is None, (
            f"Daemon exited early. Log:\n{log_file.read_text()}"
        )
    finally:
        _terminate_daemon(proc)

    log_text = log_file.read_text() if log_file.exists() else ""
    assert "Sentinel harness=codex" in log_text, (
        f"Missing 'Sentinel harness=codex' in startup log.\n"
        f"  log:\n{log_text[-2000:]}"
    )
    assert "port=19102" in log_text, (
        f"Missing 'port=19102' in startup log.\n  log:\n{log_text[-2000:]}"
    )
    assert str(codex_state_dir) in log_text, (
        f"Missing state_dir={codex_state_dir} in startup log.\n"
        f"  log:\n{log_text[-2000:]}"
    )
