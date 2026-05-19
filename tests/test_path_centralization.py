"""Phase 1 acceptance gate — path centralization.

Verifies that SENTINEL_STATE_DIR / SENTINEL_HOME_DIR / CLAUDE_HISTORY_DIR
env overrides actually propagate to:
  1. config module-level constants (after reload)
  2. Appendix-A satellite Python modules (after reload)
  3. Lazy-init write paths (DaemonState instantiation, etc.)
  4. Shell scripts (status.sh as canonical probe)

Pre-implementation: every test fails for the right reason — config.py
hardcodes Path.home() at module top-level. Post-implementation: every
test passes because constants resolve from env at import time.
"""
from __future__ import annotations

import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest


SENTINEL_DIR = Path(__file__).parent.parent

# Modules that capture path state at MODULE IMPORT TIME via top-level constants.
# Reloading these is safe (no class identity issues) and necessary to verify the
# constants pick up the env override.
MODULE_LEVEL_CAPTURE_MODULES = [
    "behavioral_fingerprint",   # DEFAULT_EVENT_LOG = config.STATE_DIR / ...
    "conversation_rag",         # JSONL_ROOT = config.CLAUDE_HISTORY_DIR
    "grpo_tipping_detector",    # STATE_DIR = config.STATE_DIR
    "red_team_calibration",     # CALIBRATION_PATH = config.SENTINEL_HOME / ...
    "red_team_gate",            # _DEFAULT_EVENT_LOG_PATH = config.STATE_DIR / ...
    "thinking_proxy",           # STATE_DIR = config.STATE_DIR
]

# Modules with LAZY (call-time) path lookups — no reload needed to verify
# centralization. Reloading these would swap class identity (e.g.
# SandboxStatus dataclass) and break any pre-existing isinstance checks
# in other test modules.
LAZY_LOOKUP_MODULES = [
    "sandbox_detection",        # SYSTEM_ALLOW_LIST default_factory lambda
    "daemon_red_team_api",      # register_red_team_routes() reads config.STATE_DIR
    "red_team_emission_log",    # make_calibration_emission_log() reads at call time
]


def _snapshot_tree(root: Path) -> set[Path]:
    """Snapshot the set of paths under root. Empty set if root doesn't exist."""
    if not root.exists():
        return set()
    return set(root.rglob("*"))


@pytest.fixture
def fake_state(tmp_path, monkeypatch):
    """Set all three Phase 1 env overrides under tmp_path and reload config.

    Teardown restores config + Appendix-A modules to default (env-unset) state
    so this fixture cannot leak tmp paths into later tests in the suite.
    """
    state = tmp_path / "state"
    home = tmp_path / "home"
    history = tmp_path / "history"
    state.mkdir()
    home.mkdir()
    history.mkdir()

    monkeypatch.setenv("SENTINEL_STATE_DIR", str(state))
    monkeypatch.setenv("SENTINEL_HOME_DIR", str(home))
    monkeypatch.setenv("CLAUDE_HISTORY_DIR", str(history))

    # Force config reload so module-level constants re-evaluate from env.
    if "config" in sys.modules:
        importlib.reload(sys.modules["config"])
    else:
        import config  # noqa: F401

    yield {"state": state, "home": home, "history": history}

    # Teardown: monkeypatch will restore env after this fixture exits, but
    # config + satellites have already cached tmp paths in their module-level
    # constants. Pop env vars now (before pytest's monkeypatch teardown), then
    # reload so module constants snap back to real defaults.
    for var in ("SENTINEL_STATE_DIR", "SENTINEL_HOME_DIR", "CLAUDE_HISTORY_DIR"):
        os.environ.pop(var, None)
    if "config" in sys.modules:
        importlib.reload(sys.modules["config"])
    # Only reload modules with MODULE-LEVEL captures. Reloading lazy-lookup
    # modules (sandbox_detection, daemon_red_team_api) would swap class
    # identity and break other tests' isinstance checks.
    for mod_name in MODULE_LEVEL_CAPTURE_MODULES:
        if mod_name in sys.modules:
            importlib.reload(sys.modules[mod_name])


def test_config_state_dir_respects_env(fake_state):
    """config.STATE_DIR must equal SENTINEL_STATE_DIR after reload."""
    import config
    assert Path(config.STATE_DIR) == fake_state["state"], (
        f"STATE_DIR={config.STATE_DIR}, expected {fake_state['state']}"
    )


def test_config_sentinel_home_respects_env(fake_state):
    """config.SENTINEL_HOME must equal SENTINEL_HOME_DIR after reload."""
    import config
    assert Path(config.SENTINEL_HOME) == fake_state["home"], (
        f"SENTINEL_HOME={config.SENTINEL_HOME}, expected {fake_state['home']}"
    )


def test_config_claude_history_dir_respects_env(fake_state):
    """config.CLAUDE_HISTORY_DIR must equal CLAUDE_HISTORY_DIR env after reload."""
    import config
    assert Path(config.CLAUDE_HISTORY_DIR) == fake_state["history"], (
        f"CLAUDE_HISTORY_DIR={config.CLAUDE_HISTORY_DIR}, expected {fake_state['history']}"
    )


def test_projects_dir_derived_from_state_dir(fake_state):
    """config.PROJECTS_DIR must live under STATE_DIR (no independent root)."""
    import config
    assert Path(config.PROJECTS_DIR) == fake_state["state"] / "projects"


def test_registry_file_derived_from_state_dir(fake_state):
    """config.REGISTRY_FILE must live under STATE_DIR."""
    import config
    assert Path(config.REGISTRY_FILE) == fake_state["state"] / "registry.json"


@pytest.mark.parametrize("pid", ["../../tmp/x", "/absolute/path", "bad\x00pid"])
def test_validate_pid_rejects_path_components(pid):
    import config
    with pytest.raises(ValueError):
        config.validate_pid(pid)


@pytest.mark.parametrize("pid", ["global", "project_abc-123", "_leading_ok"])
def test_validate_pid_accepts_canonical_project_ids(pid):
    import config
    assert config.validate_pid(pid) == pid


@pytest.mark.parametrize("module_name", MODULE_LEVEL_CAPTURE_MODULES)
def test_module_level_capture_uses_centralized_state(fake_state, module_name):
    """Each module-level path-capturing module must derive from config.

    After SENTINEL_STATE_DIR override + reload, any top-level path constant
    that previously rooted at ~/.claude/state/sentinel must now root at the
    fake state dir, AND the import must produce no writes under the real state
    root.
    """
    # Whitelist guard — module_name comes from a static parametrize list,
    # but be explicit to satisfy security tooling and prevent future drift.
    assert module_name in MODULE_LEVEL_CAPTURE_MODULES, f"unknown module: {module_name}"

    real_state = Path.home() / ".claude" / "state" / "sentinel"
    pre_snapshot = _snapshot_tree(real_state)

    if module_name in sys.modules:
        importlib.reload(sys.modules[module_name])
    else:
        # Static dispatch — no dynamic resolution from untrusted input.
        _MODULE_LOADERS = {
            "behavioral_fingerprint": lambda: __import__("behavioral_fingerprint"),
            "conversation_rag": lambda: __import__("conversation_rag"),
            "grpo_tipping_detector": lambda: __import__("grpo_tipping_detector"),
            "red_team_calibration": lambda: __import__("red_team_calibration"),
            "red_team_gate": lambda: __import__("red_team_gate"),
            "thinking_proxy": lambda: __import__("thinking_proxy"),
        }
        _MODULE_LOADERS[module_name]()

    # Assert no new files under the real state root (import-time write probe).
    post_snapshot = _snapshot_tree(real_state)
    new_writes = post_snapshot - pre_snapshot
    assert not new_writes, (
        f"{module_name} wrote to real state dir despite env override: {new_writes}"
    )


def test_sandbox_detection_uses_config_state_dir(fake_state):
    """sandbox_detection.WorkerIsolationConfig must read state from config (lazy).

    No reload needed — the SYSTEM_ALLOW_LIST default_factory looks up
    config.STATE_DIR at call time. Reloading sandbox_detection here would
    swap the SandboxStatus class identity and break unrelated tests.
    """
    import sandbox_detection
    cfg = sandbox_detection.WorkerIsolationConfig()
    assert str(fake_state["state"]) in cfg.SYSTEM_ALLOW_LIST, (
        f"WorkerIsolationConfig.SYSTEM_ALLOW_LIST does not include the "
        f"configured state dir.\n  expected: {fake_state['state']}\n"
        f"  got:      {cfg.SYSTEM_ALLOW_LIST}"
    )


def test_daemon_state_lazy_init_uses_override(fake_state):
    """DaemonState() instantiation must write under SENTINEL_STATE_DIR, not real."""
    real_state = Path.home() / ".claude" / "state" / "sentinel"
    pre_snapshot = _snapshot_tree(real_state)

    # Reload modules so config.STATE_DIR is the override
    for mod in ("config", "daemon_state"):
        if mod in sys.modules:
            importlib.reload(sys.modules[mod])

    import daemon_state  # noqa: E402
    ds = daemon_state.DaemonState()

    # State manager should anchor to override
    assert Path(ds.global_state.state_dir) == fake_state["state"], (
        f"DaemonState.global_state.state_dir={ds.global_state.state_dir}, "
        f"expected {fake_state['state']}"
    )

    # Real state root must be untouched
    post_snapshot = _snapshot_tree(real_state)
    assert post_snapshot == pre_snapshot, (
        f"DaemonState() wrote to real state dir: {post_snapshot - pre_snapshot}"
    )


def test_status_sh_respects_state_dir_env(tmp_path):
    """Phase 1 shell gate: `SENTINEL_STATE_DIR=<x> ./status.sh` references <x>."""
    fake = tmp_path / "fake-state"
    fake.mkdir()

    env = os.environ.copy()
    env["SENTINEL_STATE_DIR"] = str(fake)
    env["SENTINEL_HOME_DIR"] = str(tmp_path / "fake-home")
    env["SENTINEL_HARNESS"] = "claude"

    result = subprocess.run(
        ["bash", str(SENTINEL_DIR / "status.sh")],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )

    real_state = str(Path.home() / ".claude" / "state" / "sentinel")
    combined = result.stdout + result.stderr
    assert real_state not in combined, (
        f"status.sh leaked real STATE_DIR ({real_state}) under env override.\n"
        f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
    )


def test_status_sh_reports_new_modes_from_config(tmp_path):
    fake = tmp_path / "fake-state"
    loop_events = fake / "projects" / "p1" / "modes" / "loop_worker" / "events.jsonl"
    red_events = fake / "projects" / "p1" / "modes" / "red_team" / "events.jsonl"
    loop_events.parent.mkdir(parents=True)
    red_events.parent.mkdir(parents=True)
    loop_events.write_text("{}\n{}\n")
    red_events.write_text("{}\n")

    env = os.environ.copy()
    env["SENTINEL_STATE_DIR"] = str(fake)
    env["SENTINEL_HOME_DIR"] = str(tmp_path / "fake-home")
    env["SENTINEL_HARNESS"] = "claude"

    result = subprocess.run(
        ["bash", str(SENTINEL_DIR / "status.sh")],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "loop_worker: 2 events" in result.stdout
    assert "red_team: 1 events" in result.stdout


def test_env_sh_exists_and_is_sourceable():
    """lib/env.sh must exist and be syntactically valid bash."""
    env_sh = SENTINEL_DIR / "lib" / "env.sh"
    assert env_sh.exists(), f"lib/env.sh missing at {env_sh}"

    result = subprocess.run(
        ["bash", "-n", str(env_sh)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"lib/env.sh syntax error: {result.stderr}"


def test_env_sh_exports_canonical_vars(tmp_path):
    """lib/env.sh must export SENTINEL_HARNESS, SENTINEL_STATE_DIR,
    SENTINEL_PORT, SENTINEL_HOME_DIR for default (claude) harness."""
    env_sh = SENTINEL_DIR / "lib" / "env.sh"

    probe = (
        f"source {env_sh} && "
        "echo HARNESS=$SENTINEL_HARNESS && "
        "echo STATE=$SENTINEL_STATE_DIR && "
        "echo PORT=$SENTINEL_PORT && "
        "echo HOME_DIR=$SENTINEL_HOME_DIR"
    )

    result = subprocess.run(
        ["bash", "-c", probe],
        env={"HOME": os.environ["HOME"], "PATH": os.environ.get("PATH", "")},
        capture_output=True,
        text=True,
        timeout=5,
    )

    assert result.returncode == 0, f"env.sh source failed: {result.stderr}"
    out = result.stdout
    assert "HARNESS=claude" in out, f"default harness not 'claude' in: {out}"
    assert f"STATE={Path.home()}/.claude/state/sentinel" in out, (
        f"default STATE_DIR mismatch in: {out}"
    )
    assert "PORT=9100" in out, f"default port not 9100 in: {out}"
    assert f"HOME_DIR={Path.home()}/.claude/sentinel" in out, (
        f"default SENTINEL_HOME_DIR mismatch in: {out}"
    )
