"""Phase 4 acceptance gate — hook config canon.

Verifies that:
  1. Static `modes/<mode>/.claude/settings.json` files are deleted from
     git tracking and ignored from re-commit.
  2. The dynamic generator at `setup_terminal_dir` emits 4 events
     (UserPromptSubmit, PreToolUse, PostToolUse, Stop) under
     SENTINEL_HARNESS=claude — restoring the missing PreToolUse with
     matcher "Task|Agent".
  3. Under SENTINEL_HARNESS=codex, the generator emits
     `.codex/config.toml` with [[hooks.<EventName>]] entries that point
     to the bridge command, matching the schema verified in Phase 3
     (openai/codex rust-v0.128.0).
  4. `.gitignore` blocks any newly-generated settings.json / config.toml
     under modes/.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


SENTINEL_DIR = Path(__file__).parent.parent
TERMINALS_SH = SENTINEL_DIR / "lib" / "terminals.sh"
GITIGNORE = SENTINEL_DIR / ".gitignore"


# ---------- Static-files-deleted gate ----------

def test_no_static_mode_settings_in_git():
    """Phase 4 deletes the 7 stale static settings.json files."""
    result = subprocess.run(
        ["git", "ls-files", "modes/*/.claude/settings.json"],
        cwd=str(SENTINEL_DIR),
        capture_output=True,
        text=True,
        check=True,
    )
    tracked = [p for p in result.stdout.strip().splitlines() if p]
    assert tracked == [], (
        f"Static mode settings.json files still in git: {tracked}\n"
        "Phase 4 expects these deleted (dynamic generator is canonical)."
    )


def test_gitignore_blocks_mode_settings():
    """`.gitignore` must block recreation of settings.json under modes/."""
    contents = GITIGNORE.read_text() if GITIGNORE.exists() else ""
    assert "modes/*/.claude/settings.json" in contents, (
        ".gitignore missing 'modes/*/.claude/settings.json' pattern"
    )


def test_gitignore_blocks_mode_codex_config():
    """`.gitignore` must also block .codex/config.toml under modes/."""
    contents = GITIGNORE.read_text() if GITIGNORE.exists() else ""
    assert "modes/*/.codex/config.toml" in contents, (
        ".gitignore missing 'modes/*/.codex/config.toml' pattern"
    )


# ---------- Dynamic generator: Claude harness ----------

@pytest.fixture
def claude_terminal_dir(tmp_path):
    """Run setup_terminal_dir under SENTINEL_HARNESS=claude; return the
    generated terminal_dir for inspection. Token is read by the function
    from $STATE_DIR/daemon-token, so we seed that file."""
    project_path = tmp_path / "project"
    project_state = tmp_path / "state"
    state_root = tmp_path / "state-root"
    project_path.mkdir()
    project_state.mkdir()
    state_root.mkdir()
    (state_root / "daemon-token").write_text("token-claude-test")

    mode_template = SENTINEL_DIR / "modes" / "arch_sentinel"
    assert mode_template.exists(), "arch_sentinel mode template missing"

    env = {
        **os.environ,
        "SENTINEL_HARNESS": "claude",
        "SENTINEL_STATE_DIR": str(state_root),
        "SENTINEL_PORT": "9100",
    }

    # Source terminals.sh and call setup_terminal_dir (6 positional args).
    cmd = (
        f"source {TERMINALS_SH} && "
        f"setup_terminal_dir 'arch_sentinel' "
        f"'{mode_template}' "
        f"'{project_path}' 'proj-test' '{project_state}' '9100'"
    )
    result = subprocess.run(
        ["bash", "-c", cmd],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, (
        f"setup_terminal_dir failed: rc={result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    terminal_dir = result.stdout.strip().splitlines()[-1]
    return Path(terminal_dir)


def test_claude_settings_has_four_events(claude_terminal_dir):
    settings = claude_terminal_dir / ".claude" / "settings.json"
    assert settings.exists(), f"settings.json not generated at {settings}"
    data = json.loads(settings.read_text())
    hooks = data.get("hooks", {})
    expected = {"UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"}
    assert set(hooks.keys()) == expected, (
        f"Expected exactly 4 events {expected}, got {set(hooks.keys())}"
    )


def test_claude_pre_tool_use_matcher_is_narrow(claude_terminal_dir):
    """PreToolUse must be matcher='Task|Agent' (narrow), not '*' (broad)."""
    settings = claude_terminal_dir / ".claude" / "settings.json"
    data = json.loads(settings.read_text())
    pre_tool_use = data["hooks"]["PreToolUse"]
    assert isinstance(pre_tool_use, list) and pre_tool_use, "PreToolUse missing"
    assert pre_tool_use[0].get("matcher") == "Task|Agent", (
        f"PreToolUse matcher must be 'Task|Agent', got "
        f"{pre_tool_use[0].get('matcher')!r}"
    )


def test_claude_settings_uses_url_token_auth(claude_terminal_dir):
    """Claude harness keeps URL `?_token=` auth (HTTP-hook constraint)."""
    settings = claude_terminal_dir / ".claude" / "settings.json"
    contents = settings.read_text()
    assert "?_token=token-claude-test" in contents, (
        "Claude settings.json missing ?_token= auth shape"
    )


# ---------- Dynamic generator: Codex harness ----------

@pytest.fixture
def codex_terminal_dir(tmp_path):
    """Run setup_terminal_dir under SENTINEL_HARNESS=codex."""
    project_path = tmp_path / "project"
    project_state = tmp_path / "state"
    state_root = tmp_path / "state-root"
    project_path.mkdir()
    project_state.mkdir()
    state_root.mkdir()
    (state_root / "daemon-token").write_text("token-codex-test")

    mode_template = SENTINEL_DIR / "modes" / "arch_sentinel"

    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_STATE_DIR": str(state_root),
        "SENTINEL_PORT": "9101",
    }

    cmd = (
        f"source {TERMINALS_SH} && "
        f"setup_terminal_dir 'arch_sentinel' "
        f"'{mode_template}' "
        f"'{project_path}' 'proj-test' '{project_state}' '9101'"
    )
    result = subprocess.run(
        ["bash", "-c", cmd],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, (
        f"setup_terminal_dir failed under codex: rc={result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    terminal_dir = result.stdout.strip().splitlines()[-1]
    return Path(terminal_dir)


def test_codex_emits_config_toml(codex_terminal_dir):
    """Codex harness materializes .codex/config.toml, NOT .claude/settings.json
    for hook config (CLAUDE.md symlink is Phase 6's concern)."""
    cfg_toml = codex_terminal_dir / ".codex" / "config.toml"
    assert cfg_toml.exists(), f".codex/config.toml not generated at {cfg_toml}"


def test_codex_config_toml_has_four_event_blocks(codex_terminal_dir):
    """Each of the 4 Sentinel-targeted events has at least one [[hooks.<E>]]."""
    cfg = (codex_terminal_dir / ".codex" / "config.toml").read_text()
    for event in ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"):
        assert f"[[hooks.{event}]]" in cfg, (
            f"missing [[hooks.{event}]] block in:\n{cfg}"
        )


def test_codex_config_toml_uses_command_handler_with_bridge(codex_terminal_dir):
    """The handler must invoke a wrapper that runs codex_hook_bridge.py.

    Schema: type = 'command' + command = '<shell string>' per
    HookHandlerConfig::Command in openai/codex rust-v0.128.0.

    Phase-4 hardening (post follow-up #3): the command points at a
    per-terminal bridge_wrapper.sh which sets SENTINEL_* env then execs
    the bridge. config.toml does not embed the bridge path or env vars
    directly — that keeps the TOML basic-string robust against spaces
    or quotes in $STATE_DIR.
    """
    cfg = (codex_terminal_dir / ".codex" / "config.toml").read_text()
    assert 'type = "command"' in cfg, "config.toml missing 'type = \"command\"'"
    assert "bridge_wrapper.sh" in cfg, (
        "config.toml does not reference bridge_wrapper.sh:\n" + cfg
    )
    # And the wrapper itself must invoke codex_hook_bridge.py
    wrapper = codex_terminal_dir / ".codex" / "bridge_wrapper.sh"
    assert "codex_hook_bridge.py" in wrapper.read_text(), (
        "wrapper does not invoke codex_hook_bridge.py"
    )


def test_codex_pre_tool_use_matcher_is_broad(codex_terminal_dir):
    """PreToolUse under codex MUST use matcher='*' — Codex tool names
    differ from Claude's (no 'Task' / 'Agent' tools). A narrow Claude-shaped
    matcher silently disables PreToolUse on Codex; the I6 live probe
    confirmed shell tool calls do not match 'Task|Agent'.

    Claude keeps narrow Task|Agent (different test below).
    """
    cfg = (codex_terminal_dir / ".codex" / "config.toml").read_text()
    in_pre = False
    pre_block_lines: list[str] = []
    for line in cfg.splitlines():
        if line.strip() == "[[hooks.PreToolUse]]":
            in_pre = True
            continue
        if in_pre and line.strip().startswith("[[") and line.strip() != "[[hooks.PreToolUse.hooks]]":
            break
        if in_pre:
            pre_block_lines.append(line)
    block_text = "\n".join(pre_block_lines)
    assert 'matcher = "*"' in block_text, (
        "Codex PreToolUse must use 'matcher = \"*\"' so all tool calls "
        "fire pre_tool. Got:\n" + block_text
    )
    assert 'matcher = "Task|Agent"' not in block_text, (
        "Codex PreToolUse must NOT use the Claude-narrow Task|Agent matcher; "
        "verified live during integration: shell tool calls don't match it."
    )


def test_claude_pre_tool_use_matcher_stays_narrow(claude_terminal_dir):
    """Regression guard: Claude keeps the narrow Task|Agent matcher (preserves
    pre-Phase-6 behavior). Spec §3.4 + Phase 4 restored this for Claude."""
    settings = claude_terminal_dir / ".claude" / "settings.json"
    data = json.loads(settings.read_text())
    pre_tool_use = data["hooks"]["PreToolUse"]
    assert pre_tool_use[0].get("matcher") == "Task|Agent", (
        f"Claude PreToolUse must remain matcher='Task|Agent', got "
        f"{pre_tool_use[0].get('matcher')!r}. Codex broadens to '*' but "
        f"Claude keeps narrow."
    )


def test_codex_bridge_wrapper_propagates_env(codex_terminal_dir):
    """Generator emits a per-terminal wrapper script that sets SENTINEL_*
    env vars and runs the bridge. config.toml then references the wrapper
    path (no env vars inside TOML — robust against spaces / quotes in
    state paths)."""
    wrapper = codex_terminal_dir / ".codex" / "bridge_wrapper.sh"
    assert wrapper.exists(), f"bridge_wrapper.sh not generated at {wrapper}"
    assert os.access(wrapper, os.X_OK), "bridge_wrapper.sh is not executable"
    body = wrapper.read_text()
    assert "SENTINEL_HARNESS=codex" in body, (
        "wrapper does not export SENTINEL_HARNESS=codex:\n" + body
    )
    assert "SENTINEL_STATE_DIR=" in body, (
        "wrapper does not export SENTINEL_STATE_DIR:\n" + body
    )
    assert "codex_hook_bridge.py" in body, (
        "wrapper does not invoke the bridge:\n" + body
    )
    # The TOML command must point at the wrapper.
    cfg = (codex_terminal_dir / ".codex" / "config.toml").read_text()
    assert str(wrapper) in cfg or str(wrapper).replace("\\", "\\\\") in cfg, (
        "config.toml does not reference the wrapper path:\n" + cfg
    )


def test_codex_config_toml_robust_to_special_paths(tmp_path):
    """State path with spaces must produce a valid TOML config (wrapper
    isolates path quoting from the TOML basic string)."""
    state_root = tmp_path / "state with spaces"
    state_root.mkdir()
    (state_root / "daemon-token").write_text("tok")
    project_path = tmp_path / "project"
    project_state = tmp_path / "state"
    project_path.mkdir()
    project_state.mkdir()
    mode_template = SENTINEL_DIR / "modes" / "arch_sentinel"

    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_STATE_DIR": str(state_root),
        "SENTINEL_PORT": "9101",
    }
    cmd = (
        f"source {TERMINALS_SH} && "
        f"setup_terminal_dir 'arch_sentinel' '{mode_template}' "
        f"'{project_path}' 'proj-sp' '{project_state}' '9101'"
    )
    result = subprocess.run(
        ["bash", "-c", cmd],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    terminal_dir = Path(result.stdout.strip().splitlines()[-1])
    cfg_path = terminal_dir / ".codex" / "config.toml"

    # Must parse via canonical TOML lib
    import tomllib
    with open(cfg_path, "rb") as f:
        parsed = tomllib.load(f)
    assert "hooks" in parsed
    assert "UserPromptSubmit" in parsed["hooks"]

    # Wrapper must work as a shell script (sourceable + has correct env)
    wrapper = terminal_dir / ".codex" / "bridge_wrapper.sh"
    syntax = subprocess.run(["bash", "-n", str(wrapper)], capture_output=True, text=True)
    assert syntax.returncode == 0, f"wrapper syntax error: {syntax.stderr}"


def test_codex_no_claude_settings_under_codex(codex_terminal_dir):
    """Under codex harness, no .claude/settings.json should be written
    (Phase 4: each harness materializes its own hook config)."""
    claude_settings = codex_terminal_dir / ".claude" / "settings.json"
    assert not claude_settings.exists(), (
        f"Unexpected .claude/settings.json under codex harness: {claude_settings}"
    )


# ---------- Live smoke test: GENERATED config actually fires through Codex ----------

@pytest.mark.slow
def test_generated_codex_config_fires_hook_through_codex(tmp_path):
    """End-to-end smoke: feed the generated .codex/config.toml to a real
    `codex exec` invocation and verify the configured command (not the
    bridge — a stdin dump replacement) actually executes when the
    UserPromptSubmit event fires.

    This verifies:
    - The TOML schema is accepted by Codex 0.128.0 (not just parseable
      by tomllib).
    - The shell command embedded in `command = "..."` actually runs.
    - The hook receives the snake_case stdin payload.

    Uses the Phase 4 generator output, then post-processes to swap the
    bridge command for a stdin-dumping shell pipeline so the model auth
    state doesn't matter (UserPromptSubmit fires before the model call).
    """
    import tomllib

    state_root = tmp_path / "state-root"
    state_root.mkdir()
    (state_root / "daemon-token").write_text("smoke-test-token")
    project_path = tmp_path / "project"
    project_state = tmp_path / "state"
    project_path.mkdir()
    project_state.mkdir()

    mode_template = SENTINEL_DIR / "modes" / "arch_sentinel"
    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_STATE_DIR": str(state_root),
        "SENTINEL_PORT": "9101",
    }
    cmd = (
        f"source {TERMINALS_SH} && "
        f"setup_terminal_dir 'arch_sentinel' "
        f"'{mode_template}' "
        f"'{project_path}' 'proj-smoke' '{project_state}' '9101'"
    )
    result = subprocess.run(
        ["bash", "-c", cmd],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    terminal_dir = Path(result.stdout.strip().splitlines()[-1])
    cfg_path = terminal_dir / ".codex" / "config.toml"
    assert cfg_path.exists()

    # Sanity-check parses via canonical TOML lib
    with open(cfg_path, "rb") as f:
        tomllib.load(f)

    # Replace the bridge wrapper invocation with a stdin-dumping shell
    # script so we can verify hook execution without depending on
    # OpenAI auth (UserPromptSubmit fires before the model call).
    dump = tmp_path / "hook-stdin.json"
    dump_script = tmp_path / "dump.sh"
    dump_script.write_text(f"#!/bin/bash\ncat >> {dump}\n")
    dump_script.chmod(0o755)

    cfg_text = cfg_path.read_text()
    import re as _re
    rewritten = _re.sub(
        r'^command = "[^"]+"$',
        f'command = "{dump_script}"',
        cfg_text,
        flags=_re.MULTILINE,
    )
    assert "dump.sh" in rewritten, (
        f"command-line replacement failed; original cfg:\n{cfg_text}"
    )
    cfg_path.write_text(rewritten)

    # Set up a CODEX_HOME pointing at a config.toml that points to our generated
    # one via the [hooks] section. Simpler: copy the rewritten TOML directly to
    # CODEX_HOME/config.toml (the [[hooks.X]] structure is the same).
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    # Write a minimal config.toml that includes ONLY the [[hooks.*]] blocks
    hook_only_cfg = "model = \"gpt-5.5\"\napprovals_reviewer = \"user\"\n\n"
    hook_only_cfg += "\n".join(
        line for line in rewritten.splitlines()
        if line.startswith("[[hooks.") or line.startswith("matcher =")
        or line.startswith("type =") or line.startswith("command =")
        or line.startswith("timeout =") or line.strip() == ""
    )
    (codex_home / "config.toml").write_text(hook_only_cfg)

    # Spawn codex exec; auth will fail at model step but UserPromptSubmit
    # fires before that.
    work = tmp_path / "work"
    work.mkdir()
    proc = subprocess.Popen(
        ["codex", "exec",
         "-C", str(work),
         "--skip-git-repo-check",
         "--dangerously-bypass-approvals-and-sandbox",
         "--ephemeral",
         "smoke probe prompt"],
        env={**os.environ, "CODEX_HOME": str(codex_home)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )
    try:
        # Give codex up to 12s for the UserPromptSubmit hook to fire
        import time as _time
        for _ in range(40):
            if dump.exists() and dump.stat().st_size > 0:
                break
            _time.sleep(0.3)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

    assert dump.exists() and dump.stat().st_size > 0, (
        "Codex never invoked the configured hook command; generated TOML "
        "may not match Codex's expected schema."
    )

    # The dump should be a JSON object with snake_case fields per Codex schema.
    payload = json.loads(dump.read_text())
    assert payload.get("hook_event_name") == "UserPromptSubmit", (
        f"hook_event_name mismatch: {payload}"
    )
    assert payload.get("prompt") == "smoke probe prompt"
    assert "session_id" in payload
    assert "cwd" in payload
