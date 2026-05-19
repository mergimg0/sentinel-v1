"""Sandbox preflight — CLI verification before worker spawning.

Tests Claude CLI in an ephemeral sandbox before any real workers run.
Called once at hive orchestrator startup.

Integration: hive_orchestrator.py — call sandbox_preflight() before
first perceive/decide/act cycle.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

import config


@dataclass
class PreflightResult:
    cli_available: bool = False
    cli_version: str = ""
    test_output: str = ""
    error: str = ""


def sandbox_preflight(repo_root: str = "") -> PreflightResult:
    """Test Claude CLI in ephemeral context before spawning real workers.

    Tests: claude --print -p "echo test" → verify exit code 0 + output present.
    Uses config.py:84-86 CLAUDE_CLI, CLAUDE_PRINT_FLAGS.
    """
    result = PreflightResult()

    cli = config.CLAUDE_CLI
    flags = config.CLAUDE_PRINT_FLAGS

    try:
        proc = subprocess.run(
            [cli] + flags + ["echo preflight_ok"],
            capture_output=True, text=True,
            timeout=30,
            cwd=repo_root or None,
        )
        if proc.returncode == 0 and "preflight_ok" in proc.stdout:
            result.cli_available = True
            result.test_output = proc.stdout[:200]
        else:
            result.error = f"Exit code {proc.returncode}: {proc.stderr[:200]}"
    except FileNotFoundError:
        result.error = f"Claude CLI not found: {cli}"
    except subprocess.TimeoutExpired:
        result.error = "CLI preflight timed out (30s)"
    except Exception as e:
        result.error = str(e)

    # Get version if available
    try:
        ver = subprocess.run(
            [cli, "--version"], capture_output=True, text=True, timeout=5,
        )
        if ver.returncode == 0:
            result.cli_version = ver.stdout.strip()[:50]
    except Exception:
        pass

    return result
