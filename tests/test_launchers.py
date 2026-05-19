"""Phase 5 acceptance gate — launcher extraction & continuity.

Verifies that:
  1. lib/launcher_claude.sh invokes `claude` with --dangerously-skip-permissions
     + --add-dir $project_path. Prompt-vs-interactive branching works.
  2. lib/launcher_codex.sh:
     - Cycle 1 (no last_session.json): runs `codex exec -C $terminal_dir
       --add-dir $project_path --dangerously-bypass-approvals-and-sandbox`
     - Cycle 2 (last_session.json present): runs `codex exec resume
       --dangerously-bypass-approvals-and-sandbox <session_id> "$prompt"`
       from cwd=$terminal_dir (per spec §3.6 — resume doesn't accept -C).
     - Q3 verdict: bypass-sandbox is REQUIRED on resume so the resumed
       session retains file access (resume rebuilds config from CLI; no
       --add-dir flag exists, so sandbox bypass is the only viable scope).
  3. lib/codex_session_capture.py reads ~/.codex/sessions/...rollout-*.jsonl
     line 1, finds the latest session_meta with cwd matching the launcher's
     terminal_dir, and writes $terminal_dir/.codex/last_session.json with
     the schema in spec Appendix C.
  4. lib/auto_consume.sh is extracted from terminals.sh:140-212 and is
     callable as a standalone script with launcher path parameterized.

Stub binaries pattern: drop a fake `claude` / `codex` shell script onto
PATH that records its invocation to a log file, so we can assert the
exact argv the launcher passed.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


SENTINEL_DIR = Path(__file__).parent.parent
LAUNCHER_CLAUDE = SENTINEL_DIR / "lib" / "launcher_claude.sh"
LAUNCHER_CODEX = SENTINEL_DIR / "lib" / "launcher_codex.sh"
SESSION_CAPTURE = SENTINEL_DIR / "lib" / "codex_session_capture.py"
AUTO_CONSUME = SENTINEL_DIR / "lib" / "auto_consume.sh"


def _stub_bin(tmp_path: Path, name: str) -> Path:
    """Create a stub binary that records its argv + cwd to <name>-invocations.log
    and returns 0. Drop in a tmp dir; caller prepends to PATH."""
    bindir = tmp_path / "stubs"
    bindir.mkdir(exist_ok=True)
    log = tmp_path / f"{name}-invocations.log"
    script = bindir / name
    script.write_text(
        f"""#!/bin/bash
echo "{name} cwd=$(pwd) argv=$*" >> "{log}"
echo "stub-{name}: $*"
exit 0
"""
    )
    script.chmod(0o755)
    return bindir


# ---------- launcher_claude.sh ----------

def test_launcher_claude_exists():
    assert LAUNCHER_CLAUDE.exists(), "lib/launcher_claude.sh missing"


def test_launcher_claude_invokes_claude_with_add_dir(tmp_path):
    """Args: <terminal_dir> <project_path> <mode> [prompt]"""
    bindir = _stub_bin(tmp_path, "claude")
    log = tmp_path / "claude-invocations.log"

    terminal_dir = tmp_path / "term"
    project_path = tmp_path / "proj"
    terminal_dir.mkdir()
    project_path.mkdir()

    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    result = subprocess.run(
        ["bash", str(LAUNCHER_CLAUDE), str(terminal_dir), str(project_path), "arch_sentinel"],
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, f"launcher rc={result.returncode}: {result.stderr}"
    assert log.exists(), "claude stub never invoked"
    log_text = log.read_text()
    assert "--dangerously-skip-permissions" in log_text, (
        f"missing --dangerously-skip-permissions: {log_text}"
    )
    assert f"--add-dir {project_path}" in log_text, (
        f"missing --add-dir: {log_text}"
    )
    # cwd must be terminal_dir
    assert f"cwd={terminal_dir}" in log_text, f"wrong cwd: {log_text}"


def test_launcher_claude_with_prompt_uses_dash_p(tmp_path):
    bindir = _stub_bin(tmp_path, "claude")
    log = tmp_path / "claude-invocations.log"

    terminal_dir = tmp_path / "term"
    project_path = tmp_path / "proj"
    terminal_dir.mkdir()
    project_path.mkdir()

    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    subprocess.run(
        ["bash", str(LAUNCHER_CLAUDE), str(terminal_dir), str(project_path),
         "arch_sentinel", "do the thing"],
        env=env, capture_output=True, text=True, timeout=10, check=True,
    )
    log_text = log.read_text()
    assert "-p" in log_text and "do the thing" in log_text, (
        f"missing -p prompt: {log_text}"
    )


# ---------- launcher_codex.sh ----------

def test_launcher_codex_exists():
    assert LAUNCHER_CODEX.exists(), "lib/launcher_codex.sh missing"


def test_launcher_codex_cycle1_uses_exec_with_add_dir(tmp_path):
    """No last_session.json → fresh `codex exec -C ... --add-dir ...`."""
    bindir = _stub_bin(tmp_path, "codex")
    log = tmp_path / "codex-invocations.log"

    terminal_dir = tmp_path / "term"
    project_path = tmp_path / "proj"
    terminal_dir.mkdir()
    project_path.mkdir()

    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    subprocess.run(
        ["bash", str(LAUNCHER_CODEX), str(terminal_dir), str(project_path),
         "arch_sentinel", "first prompt"],
        env=env, capture_output=True, text=True, timeout=10, check=True,
    )
    log_text = log.read_text()
    assert "exec" in log_text and "resume" not in log_text.split("\n")[0], (
        f"cycle 1 should use 'codex exec', not resume: {log_text}"
    )
    assert f"-C {terminal_dir}" in log_text, f"missing -C: {log_text}"
    assert f"--add-dir {project_path}" in log_text, f"missing --add-dir: {log_text}"
    assert "--dangerously-bypass-approvals-and-sandbox" in log_text, (
        f"missing bypass-sandbox: {log_text}"
    )
    assert "--skip-git-repo-check" in log_text, f"missing --skip-git-repo-check: {log_text}"


def test_launcher_codex_cycle2_uses_resume_when_last_session_exists(tmp_path):
    """last_session.json present → `codex exec resume <id> "prompt"` from terminal_dir."""
    bindir = _stub_bin(tmp_path, "codex")
    log = tmp_path / "codex-invocations.log"

    terminal_dir = tmp_path / "term"
    project_path = tmp_path / "proj"
    terminal_dir.mkdir()
    project_path.mkdir()
    (terminal_dir / ".codex").mkdir()
    (terminal_dir / ".codex" / "last_session.json").write_text(json.dumps({
        "session_id": "019df-cycle1-uuid",
        "project_id": "proj",
        "mode": "arch_sentinel",
        "cwd": str(terminal_dir),
        "updated_at": "2026-05-05T00:00:00+00:00",
    }))

    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    subprocess.run(
        ["bash", str(LAUNCHER_CODEX), str(terminal_dir), str(project_path),
         "arch_sentinel", "second prompt"],
        env=env, capture_output=True, text=True, timeout=10, check=True,
    )
    log_text = log.read_text()
    # Resume should be the first arg after `codex`
    assert "exec resume" in log_text, f"cycle 2 should use 'exec resume': {log_text}"
    assert "019df-cycle1-uuid" in log_text, f"missing session_id: {log_text}"
    assert "second prompt" in log_text, f"missing prompt: {log_text}"
    # cwd must be $terminal_dir (resume doesn't accept -C)
    assert f"cwd={terminal_dir}" in log_text, (
        f"resume must be invoked from terminal_dir cwd; got: {log_text}"
    )
    # bypass-sandbox required for the resumed session to retain file access
    assert "--dangerously-bypass-approvals-and-sandbox" in log_text, (
        f"missing bypass-sandbox on resume: {log_text}"
    )


def test_launcher_codex_interactive_no_resume_when_no_prompt(tmp_path):
    """No prompt → interactive `codex -C ... --add-dir ...` (resume is exec-only)."""
    bindir = _stub_bin(tmp_path, "codex")
    log = tmp_path / "codex-invocations.log"

    terminal_dir = tmp_path / "term"
    project_path = tmp_path / "proj"
    terminal_dir.mkdir()
    project_path.mkdir()

    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    subprocess.run(
        ["bash", str(LAUNCHER_CODEX), str(terminal_dir), str(project_path),
         "arch_sentinel"],
        env=env, capture_output=True, text=True, timeout=10, check=True,
    )
    log_text = log.read_text()
    # Interactive mode: no `exec` (it's the wrapper without subcommand)
    assert "exec" not in log_text.split(" argv=")[1].split()[0], (
        f"interactive launch must not use 'exec': {log_text}"
    )
    assert f"-C {terminal_dir}" in log_text, f"missing -C: {log_text}"
    assert "--dangerously-bypass-approvals-and-sandbox" in log_text


# ---------- codex_session_capture.py ----------

def test_session_capture_exists():
    assert SESSION_CAPTURE.exists(), "lib/codex_session_capture.py missing"


def test_session_capture_writes_last_session_json(tmp_path):
    """Given a fake rollout under ~/.codex/sessions/.../rollout-*.jsonl
    whose session_meta.cwd matches terminal_dir, capture writes
    last_session.json with the spec'd schema."""
    fake_codex_home = tmp_path / ".codex"
    sessions = fake_codex_home / "sessions" / "2026" / "05" / "05"
    sessions.mkdir(parents=True)

    terminal_dir = tmp_path / "term"
    terminal_dir.mkdir()

    # Write two rollouts using the real Codex 0.128.0 nested-payload
    # schema (verified against ~/.codex/sessions/.../rollout-*.jsonl).
    matching_rollout = sessions / "rollout-2026-05-05T01-00-00-aaa.jsonl"
    matching_rollout.write_text(json.dumps({
        "timestamp": "2026-05-05T01:00:00Z",
        "type": "session_meta",
        "payload": {
            "id": "uuid-target",
            "cwd": str(terminal_dir),
            "originator": "codex-cli",
            "cli_version": "0.128.0",
            "source": "exec",
            "model_provider": "openai",
        },
    }) + "\n")

    other_rollout = sessions / "rollout-2026-05-05T00-00-00-bbb.jsonl"
    other_rollout.write_text(json.dumps({
        "timestamp": "2026-05-05T00:00:00Z",
        "type": "session_meta",
        "payload": {"id": "uuid-other", "cwd": "/some/other/path"},
    }) + "\n")

    env = {**os.environ, "HOME": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, str(SESSION_CAPTURE),
         str(terminal_dir), "proj-test", "arch_sentinel"],
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, (
        f"session_capture failed: rc={result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )

    last = terminal_dir / ".codex" / "last_session.json"
    assert last.exists(), f"last_session.json not written at {last}"
    data = json.loads(last.read_text())
    assert data["session_id"] == "uuid-target", (
        f"wrong session_id captured: {data}"
    )
    assert data["project_id"] == "proj-test"
    assert data["mode"] == "arch_sentinel"
    assert data["cwd"] == str(terminal_dir)
    assert "updated_at" in data and "T" in data["updated_at"]


def test_session_capture_handles_top_level_schema_back_compat(tmp_path):
    """Older Codex / future schema variants might emit id/cwd at top level
    instead of under `payload`. The capture parser must accept both."""
    fake_codex_home = tmp_path / ".codex"
    sessions = fake_codex_home / "sessions" / "2026" / "05" / "05"
    sessions.mkdir(parents=True)

    terminal_dir = tmp_path / "term"
    terminal_dir.mkdir()

    # Top-level shape (older / hypothetical future schema)
    rollout = sessions / "rollout-2026-05-05T02-00-00-c.jsonl"
    rollout.write_text(json.dumps({
        "type": "session_meta",
        "id": "uuid-toplevel",
        "cwd": str(terminal_dir),
    }) + "\n")

    env = {**os.environ, "HOME": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, str(SESSION_CAPTURE),
         str(terminal_dir), "proj-bc", "arch_sentinel"],
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0
    last = terminal_dir / ".codex" / "last_session.json"
    assert last.exists(), "back-compat top-level schema not captured"
    data = json.loads(last.read_text())
    assert data["session_id"] == "uuid-toplevel", (
        f"top-level id not picked up: {data}"
    )


def test_session_capture_no_match_no_write(tmp_path):
    """If no rollout matches terminal_dir cwd, capture writes nothing
    and exits 0 (best-effort)."""
    fake_codex_home = tmp_path / ".codex"
    sessions = fake_codex_home / "sessions" / "2026" / "05" / "05"
    sessions.mkdir(parents=True)

    rollout = sessions / "rollout-2026-05-05T00-00-00-x.jsonl"
    rollout.write_text(json.dumps({
        "timestamp": "2026-05-05T00:00:00Z",
        "type": "session_meta",
        "payload": {"id": "uuid", "cwd": "/never/matches"},
    }) + "\n")

    terminal_dir = tmp_path / "term"
    terminal_dir.mkdir()

    env = {**os.environ, "HOME": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, str(SESSION_CAPTURE),
         str(terminal_dir), "proj-test", "arch_sentinel"],
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0
    assert not (terminal_dir / ".codex" / "last_session.json").exists(), (
        "capture wrote last_session.json despite no matching rollout"
    )


# ---------- auto_consume.sh extraction ----------

def test_auto_consume_sh_exists():
    """Phase 5 extracts the auto-consume loop heredoc from
    terminals.sh:140-212 into lib/auto_consume.sh."""
    assert AUTO_CONSUME.exists(), "lib/auto_consume.sh missing"


def test_auto_consume_sh_is_syntactically_valid():
    """bash -n must succeed."""
    result = subprocess.run(
        ["bash", "-n", str(AUTO_CONSUME)],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, f"auto_consume.sh syntax error: {result.stderr}"


def test_auto_consume_sh_references_launcher_var():
    """Per spec §6.5, the extracted loop must be parametrized on launcher
    path (so codex harness can substitute its launcher)."""
    contents = AUTO_CONSUME.read_text()
    assert "LAUNCHER" in contents or "launcher" in contents, (
        "auto_consume.sh does not reference a launcher parameter"
    )


def test_auto_consume_codex_no_fresh_fallback():
    """Phase 5 follow-up: when last_session.json is absent, auto_consume.sh
    must NOT start a fresh `codex exec` (would lose project_path).
    It logs and skips instead — cycle 1 of launcher_codex.sh is the
    canonical place that creates last_session.json."""
    body = AUTO_CONSUME.read_text()
    codex_block_start = body.find("codex)")
    codex_block_end = body.find(";;", codex_block_start)
    codex_branch = body[codex_block_start:codex_block_end]
    assert "skipping" in codex_branch or "skip" in codex_branch, (
        "codex branch does not skip when no last_session.json:\n" + codex_branch
    )
    fresh_count = codex_branch.count("codex exec ")
    resume_count = codex_branch.count("codex exec resume")
    assert fresh_count == resume_count, (
        f"codex branch starts a fresh `codex exec` (count={fresh_count}); "
        f"only `codex exec resume` should remain ({resume_count}):\n{codex_branch}"
    )


def test_start_sh_mode_dispatch_uses_launcher():
    """start.sh `mode <name>` path must invoke lib/launcher_*.sh,
    not bare `claude` (Phase 5 wiring)."""
    body = (SENTINEL_DIR / "start.sh").read_text()
    assert ("lib/launcher_${SENTINEL_HARNESS}.sh" in body or
            "lib/launcher_$SENTINEL_HARNESS.sh" in body), (
        "start.sh does not route through harness-aware launcher"
    )
    mode_idx = body.find("    mode)")
    assert mode_idx != -1, "could not locate `mode)` case"
    end_idx = body.find("    ;;", mode_idx)
    mode_block = body[mode_idx:end_idx]
    assert "exec claude " not in mode_block, (
        "start.sh `mode)` still has `exec claude`:\n" + mode_block
    )


def test_terminals_sh_generated_launcher_uses_launcher_dispatch():
    """The setup_terminal_dir → open_terminal heredoc must emit launcher_*.sh
    invocations into the generated launcher script, not bare claude."""
    body = (SENTINEL_DIR / "lib" / "terminals.sh").read_text()
    assert "lib/launcher_$SENTINEL_HARNESS.sh" in body, (
        "terminals.sh launcher heredoc missing launcher_${SENTINEL_HARNESS}.sh"
    )
    assert "launcher_codex.sh" in body, (
        "terminals.sh missing codex resume branch via launcher_codex.sh"
    )


def test_launcher_codex_runs_capture_after_nonzero_exec(tmp_path):
    """When `codex exec` exits non-zero (e.g. model 401 / network blip),
    capture MUST still run so the next cycle resumes the just-failed
    session rather than a prior one. Regression guard: do not `set -e`
    above the capture step in launcher_codex.sh."""
    bindir = tmp_path / "stubs"
    bindir.mkdir()
    log = tmp_path / "calls.log"

    codex_stub = bindir / "codex"
    codex_stub.write_text(f"""#!/bin/bash
echo "codex argv=$*" >> {log}
exit 7
""")
    codex_stub.chmod(0o755)

    real_python = sys.executable
    py_stub = bindir / "python3"
    py_stub.write_text(f"""#!/bin/bash
case "$1" in
  *codex_session_capture.py*)
    echo "capture argv=$*" >> {log}
    exit 0
    ;;
esac
{real_python} "$@"
""")
    py_stub.chmod(0o755)

    terminal_dir = tmp_path / "term"
    project_path = tmp_path / "proj"
    terminal_dir.mkdir()
    project_path.mkdir()

    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    proc = subprocess.run(
        ["bash", str(LAUNCHER_CODEX), str(terminal_dir), str(project_path),
         "arch_sentinel", "first prompt"],
        env=env, capture_output=True, text=True, timeout=10,
    )
    # launcher must propagate codex's rc
    assert proc.returncode == 7, (
        f"launcher should propagate codex rc=7, got rc={proc.returncode}\n"
        f"stderr: {proc.stderr}"
    )
    log_text = log.read_text()
    assert "capture argv=" in log_text, (
        "capture did not run after non-zero codex exec — `set -e` regression?\n"
        + log_text
    )


def test_launcher_codex_runs_capture_after_interactive_exit(tmp_path):
    """Interactive `codex` (no exec) exits → capture must still run.
    Without this, auto-consume resumes the initial one-shot exec session,
    not the human-visible TUI session that just ended."""
    bindir = tmp_path / "stubs"
    bindir.mkdir()
    log = tmp_path / "calls.log"

    codex_stub = bindir / "codex"
    codex_stub.write_text(f"""#!/bin/bash
echo "codex argv=$*" >> {log}
exit 0
""")
    codex_stub.chmod(0o755)

    real_python = sys.executable
    py_stub = bindir / "python3"
    py_stub.write_text(f"""#!/bin/bash
case "$1" in
  *codex_session_capture.py*)
    echo "capture argv=$*" >> {log}
    exit 0
    ;;
esac
{real_python} "$@"
""")
    py_stub.chmod(0o755)

    terminal_dir = tmp_path / "term"
    project_path = tmp_path / "proj"
    terminal_dir.mkdir()
    project_path.mkdir()

    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    proc = subprocess.run(
        ["bash", str(LAUNCHER_CODEX), str(terminal_dir), str(project_path),
         "arch_sentinel"],  # no prompt → interactive branch
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert proc.returncode == 0, f"interactive launcher rc={proc.returncode}"
    log_text = log.read_text()
    # codex was called with -C / --add-dir / bypass-sandbox (interactive shape)
    assert "argv=-C" in log_text, f"interactive codex not invoked: {log_text}"
    # And capture ran AFTER the interactive call
    assert "capture argv=" in log_text, (
        "capture did not run after interactive Codex TUI exit — `exec codex` regression?\n"
        + log_text
    )


def test_launcher_codex_runs_capture_after_exec(tmp_path):
    """After `codex exec` returns, launcher_codex.sh must invoke
    codex_session_capture.py so the next cycle can resume."""
    bindir = tmp_path / "stubs"
    bindir.mkdir()
    log = tmp_path / "calls.log"

    codex_stub = bindir / "codex"
    codex_stub.write_text(f"""#!/bin/bash
echo "codex argv=$*" >> {log}
exit 0
""")
    codex_stub.chmod(0o755)

    real_python = sys.executable
    py_stub = bindir / "python3"
    py_stub.write_text(f"""#!/bin/bash
case "$1" in
  *codex_session_capture.py*)
    echo "capture argv=$*" >> {log}
    exit 0
    ;;
esac
{real_python} "$@"
""")
    py_stub.chmod(0o755)

    terminal_dir = tmp_path / "term"
    project_path = tmp_path / "proj"
    terminal_dir.mkdir()
    project_path.mkdir()

    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    subprocess.run(
        ["bash", str(LAUNCHER_CODEX), str(terminal_dir), str(project_path),
         "arch_sentinel", "first prompt"],
        env=env, capture_output=True, text=True, timeout=10, check=True,
    )

    log_text = log.read_text()
    assert "codex argv=exec -C" in log_text, f"codex exec not invoked: {log_text}"
    assert "capture argv=" in log_text, (
        "codex_session_capture.py not invoked after codex exec:\n" + log_text
    )
