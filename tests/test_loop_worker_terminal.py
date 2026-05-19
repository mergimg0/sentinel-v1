"""Phase 2 acceptance gate for the Loop Worker mode terminal.

Verifies:
  1. modes/loop_worker/prompt.md exists as a regular file (not symlink).
  2. modes/loop_worker/data/ subdir exists (mirrors red_team layout).
  3. setup_terminal_dir 'loop_worker' under the claude harness produces a
     CLAUDE.md symlink → prompt.md and a terminal_dir whose basename is
     'loop_worker' (so /consume/loop_worker matches lib/terminals.sh:149's
     mode-name derivation).
  4. start.sh help-text usage strings mention loop_worker (informational —
     the parser only checks `[ -d "$mode_dir" ]`).
  5. Spec Amendment A1.1: daemon_hooks.py /hook/stop handler emits a
     mode_stop event_log entry when req.cwd is a mode-terminal path. Without
     this, I6 transcript discovery in Phase 5 has no data to scan.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path


SENTINEL_DIR = Path(__file__).parent.parent
TERMINALS_SH = SENTINEL_DIR / "lib" / "terminals.sh"
LOOP_WORKER_DIR = SENTINEL_DIR / "modes" / "loop_worker"


# ---------------------------------------------------------------------------
# Mode template layout
# ---------------------------------------------------------------------------


def test_loop_worker_prompt_md_exists():
    p = LOOP_WORKER_DIR / "prompt.md"
    assert p.exists(), "modes/loop_worker/prompt.md missing"
    assert p.is_file() and not p.is_symlink(), (
        "modes/loop_worker/prompt.md must be a regular file, not a symlink"
    )
    body = p.read_text()
    assert "Loop Worker" in body, "prompt.md must identify the mode"
    # Spec D10 + Appendix D: prompt prohibits Edit/Write tool calls explicitly.
    assert "Edit" in body and "Write" in body and "NotebookEdit" in body, (
        "prompt.md must explicitly forbid Edit, Write, and NotebookEdit tool calls"
    )


def test_loop_worker_data_dir_exists():
    d = LOOP_WORKER_DIR / "data"
    assert d.is_dir(), "modes/loop_worker/data/ directory missing"


# ---------------------------------------------------------------------------
# setup_terminal_dir materialization
# ---------------------------------------------------------------------------


def _setup_terminal_dir(tmp_path: Path, harness: str = "claude") -> Path:
    project_path = tmp_path / "project"
    project_state = tmp_path / "state"
    state_root = tmp_path / "state-root"
    project_path.mkdir()
    project_state.mkdir()
    state_root.mkdir()
    (state_root / "daemon-token").write_text("tok-test")

    mode_template = LOOP_WORKER_DIR
    port = "9100" if harness == "claude" else "9101"
    env = {
        **os.environ,
        "SENTINEL_HARNESS": harness,
        "SENTINEL_STATE_DIR": str(state_root),
        "SENTINEL_PORT": port,
    }
    cmd = (
        f"source {TERMINALS_SH} && "
        f"setup_terminal_dir 'loop_worker' '{mode_template}' "
        f"'{project_path}' 'proj-test' '{project_state}' '{port}'"
    )
    result = subprocess.run(
        ["bash", "-c", cmd],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, (
        f"setup_terminal_dir failed under {harness}: rc={result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    return Path(result.stdout.strip().splitlines()[-1])


def test_setup_terminal_dir_claude_harness(tmp_path):
    terminal_dir = _setup_terminal_dir(tmp_path, "claude")
    assert terminal_dir.name == "loop_worker", (
        f"terminal_dir basename must be 'loop_worker' (lib/terminals.sh:149 derives "
        f"mode name from this); got {terminal_dir.name!r}"
    )
    claude_md = terminal_dir / "CLAUDE.md"
    assert claude_md.is_symlink(), "CLAUDE.md must be a symlink under claude harness"
    assert claude_md.resolve() == (LOOP_WORKER_DIR / "prompt.md").resolve()
    assert (terminal_dir / ".claude" / "settings.json").exists()


def test_setup_terminal_dir_codex_harness(tmp_path):
    terminal_dir = _setup_terminal_dir(tmp_path, "codex")
    assert terminal_dir.name == "loop_worker"
    agents_md = terminal_dir / "AGENTS.md"
    assert agents_md.is_symlink(), "AGENTS.md must be a symlink under codex harness"
    assert agents_md.resolve() == (LOOP_WORKER_DIR / "prompt.md").resolve()
    assert not (terminal_dir / "CLAUDE.md").exists(), (
        "Codex harness must not emit CLAUDE.md"
    )


# ---------------------------------------------------------------------------
# start.sh help text
# ---------------------------------------------------------------------------


def test_start_sh_help_text_mentions_loop_worker():
    body = (SENTINEL_DIR / "start.sh").read_text()
    # Both 'launch-mode' and 'mode' usage strings must list the new mode for
    # human discoverability. The parser itself uses [ -d "$mode_dir" ] so the
    # whitelist is informational, but the help text drives users.
    occurrences = body.count("loop_worker")
    assert occurrences >= 2, (
        f"start.sh should reference loop_worker in both 'launch-mode' and "
        f"'mode' usage lines; found {occurrences}"
    )


# ---------------------------------------------------------------------------
# Spec Amendment A1.1: mode_stop instrumentation in daemon_hooks
# ---------------------------------------------------------------------------


def test_daemon_hooks_emits_mode_stop_event():
    """A1.1: /hook/stop must emit an event_log mode_stop entry for mode terminals.

    Without this, I6 transcript discovery in Phase 5 has nothing to read.
    Structural assertion — exercises pattern presence rather than full daemon
    spin-up. The Phase 5 integration suite live-verifies the actual flow.
    """
    body = (SENTINEL_DIR / "daemon_hooks.py").read_text()

    # Locate the hook_stop coroutine body and verify the instrumentation lives
    # inside it (not in some unrelated handler that happens to share keywords).
    match = re.search(
        r"async def hook_stop\(.*?\) -> dict:\n(.*?)(?=\n    @app\.|\nasync def |\Z)",
        body,
        re.DOTALL,
    )
    assert match, "hook_stop coroutine not found in daemon_hooks.py"
    handler_body = match.group(1)

    assert "mode_stop" in handler_body, (
        "A1.1: hook_stop must emit a 'mode_stop' event_log entry. "
        "Without it, the I6 transcript discovery test in Phase 5 cannot "
        "find loop_worker transcripts and would pass vacuously."
    )
    assert "is_mode_terminal" in handler_body, (
        "A1.1: hook_stop must gate the mode_stop emission on is_mode_terminal(req.cwd)."
    )
    # The payload must carry transcript_path so I6 can scan transcripts.
    assert "transcript_path" in handler_body
