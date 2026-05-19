"""Phase 6 acceptance gate — prompt materialization per harness.

Verifies that:
  1. modes/<mode>/CLAUDE.md is renamed to modes/<mode>/prompt.md (12 files).
  2. setup_terminal_dir under SENTINEL_HARNESS=claude produces a CLAUDE.md
     symlink pointing to the mode's prompt.md (and no AGENTS.md).
  3. setup_terminal_dir under SENTINEL_HARNESS=codex produces an AGENTS.md
     symlink pointing to the mode's prompt.md (and no CLAUDE.md).
  4. claim_code_verifier.py and register_laundering.py recognize AGENTS.md
     in addition to CLAUDE.md (filename matchers updated).
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest


SENTINEL_DIR = Path(__file__).parent.parent
TERMINALS_SH = SENTINEL_DIR / "lib" / "terminals.sh"

ALL_MODES = [
    "arch_sentinel",
    "coach",
    "counterpart_analyst",
    "idea_reactor",
    "insight_miner",
    "interview_copilot",
    "loop_worker",
    "orange_team",
    "prompt_forge",
    "red_team",
    "rubber_duck",
    "silent_attend",
    "token_economist",
]


# ---------- Source rename ----------

@pytest.mark.parametrize("mode", ALL_MODES)
def test_mode_has_prompt_md(mode):
    """Every mode template ships prompt.md (the canonical body source)."""
    p = SENTINEL_DIR / "modes" / mode / "prompt.md"
    assert p.exists(), f"modes/{mode}/prompt.md missing"
    assert p.is_file() and not p.is_symlink(), (
        f"modes/{mode}/prompt.md must be a regular file, not a symlink"
    )


@pytest.mark.parametrize("mode", ALL_MODES)
def test_mode_has_no_static_claude_md(mode):
    """After Phase 6 rename, modes/<mode>/CLAUDE.md should NOT exist as a
    regular file (the source is now prompt.md)."""
    claude_md = SENTINEL_DIR / "modes" / mode / "CLAUDE.md"
    if claude_md.exists():
        # If something accidentally re-creates a static CLAUDE.md, the
        # generator's symlink would be overwritten — fail loudly.
        assert claude_md.is_symlink(), (
            f"modes/{mode}/CLAUDE.md exists as a regular file but Phase 6 "
            "renamed it to prompt.md. Either delete it or it's a stale leftover."
        )


def test_mode_directory_names_match_config_all_modes():
    import config

    expected = set(config.ALL_MODES)
    present = {p.name for p in (SENTINEL_DIR / "modes").iterdir() if p.is_dir()}
    assert not [name for name in present if "-" in name]
    assert expected <= present


# ---------- Per-harness terminal_dir materialization ----------

def _setup_terminal_dir(harness: str, mode: str, tmp_path: Path) -> Path:
    project_path = tmp_path / "project"
    project_state = tmp_path / "state"
    state_root = tmp_path / "state-root"
    project_path.mkdir()
    project_state.mkdir()
    state_root.mkdir()
    (state_root / "daemon-token").write_text("tok-test")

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
        f"'{project_path}' 'proj-test' '{project_state}' "
        f"'{9100 if harness == 'claude' else 9101}'"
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


def test_claude_harness_emits_claude_md_symlink(tmp_path):
    terminal_dir = _setup_terminal_dir("claude", "arch_sentinel", tmp_path)
    claude_md = terminal_dir / "CLAUDE.md"
    agents_md = terminal_dir / "AGENTS.md"

    assert claude_md.exists(), f"CLAUDE.md not emitted at {claude_md}"
    assert claude_md.is_symlink(), "CLAUDE.md must be a symlink"
    target = claude_md.resolve()
    assert target == (SENTINEL_DIR / "modes" / "arch_sentinel" / "prompt.md").resolve(), (
        f"CLAUDE.md does not point at prompt.md; resolves to {target}"
    )
    assert not agents_md.exists(), (
        f"Unexpected AGENTS.md under claude harness: {agents_md}"
    )


def test_codex_harness_emits_agents_md_symlink(tmp_path):
    terminal_dir = _setup_terminal_dir("codex", "arch_sentinel", tmp_path)
    claude_md = terminal_dir / "CLAUDE.md"
    agents_md = terminal_dir / "AGENTS.md"

    assert agents_md.exists(), f"AGENTS.md not emitted at {agents_md}"
    assert agents_md.is_symlink(), "AGENTS.md must be a symlink"
    target = agents_md.resolve()
    assert target == (SENTINEL_DIR / "modes" / "arch_sentinel" / "prompt.md").resolve(), (
        f"AGENTS.md does not point at prompt.md; resolves to {target}"
    )
    assert not claude_md.exists(), (
        f"Unexpected CLAUDE.md under codex harness: {claude_md}"
    )


# ---------- Filename matcher updates ----------

def test_claim_code_verifier_excludes_agents_md():
    """claim_code_verifier.py's pathspec exclusions must list AGENTS.md
    alongside CLAUDE.md so codex-mode terminal dirs don't leak claims."""
    body = (SENTINEL_DIR / "claim_code_verifier.py").read_text()
    assert ":(exclude)CLAUDE.md" in body, "claim_code_verifier missing CLAUDE.md exclude"
    assert ":(exclude)AGENTS.md" in body, (
        "claim_code_verifier missing AGENTS.md exclude — Phase 6 must add it"
    )


def test_register_laundering_recognizes_agents_md():
    """register_laundering.py docstring/comments must reference AGENTS.md
    so the heuristic at least documents the per-harness prompt artifact."""
    body = (SENTINEL_DIR / "register_laundering.py").read_text()
    assert "AGENTS.md" in body, (
        "register_laundering.py does not mention AGENTS.md — Phase 6 must add it"
    )
