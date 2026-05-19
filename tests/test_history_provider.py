"""Phase 7 acceptance gate — history & thinking adapters.

Verifies that:
  1. `HistoryProvider` ABC is defined in conversation_rag.py with
     iter_sessions_for_cwd / load_session_meta / load_events.
  2. `ClaudeJsonlHistoryProvider` implements the ABC against
     ~/.claude/projects/<slug>/*.jsonl (existing behavior).
  3. `CodexHistoryProvider` reads ~/.codex/sessions rollout JSONL and
     normalizes Codex wrapper records into cwd/text events.
  4. `make_history_provider(harness=...)` returns the right impl.
  5. Daemon admin endpoints `/thinking/blocks` and `/thinking/stats`
     under SENTINEL_HARNESS=codex return provider-backed payloads.
  6. thinking_proxy.py module documents the Claude/Anthropic-only gate
     near its `__main__` block (per spec §6 Phase 7 step 5).
"""
from __future__ import annotations

import http.client
import importlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest


SENTINEL_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(SENTINEL_DIR))


def _write_codex_rollout(
    sessions_root: Path,
    cwd: Path,
    *,
    session_id: str = "019e0000-0000-7000-8000-000000000001",
    assistant_text: str = "Codex assistant finding with enough detail for archive tests.",
) -> Path:
    jsonl = sessions_root / "2026" / "05" / "10" / f"rollout-2026-05-10T12-00-00-{session_id}.jsonl"
    jsonl.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "timestamp": "2026-05-10T12:00:00.000Z",
            "type": "session_meta",
            "payload": {"id": session_id, "cwd": str(cwd), "model": "gpt-5"},
        },
        {
            "timestamp": "2026-05-10T12:00:01.000Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "please inspect the project"}],
            },
        },
        {
            "timestamp": "2026-05-10T12:00:02.000Z",
            "type": "turn_context",
            "payload": {"turn_id": "turn-1", "cwd": str(cwd)},
        },
        {
            "timestamp": "2026-05-10T12:00:03.000Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": assistant_text}],
            },
        },
    ]
    jsonl.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    return jsonl


# ---------- ABC interface ----------

def test_history_provider_abc_exists():
    import conversation_rag
    assert hasattr(conversation_rag, "HistoryProvider"), (
        "conversation_rag.HistoryProvider missing"
    )
    cls = conversation_rag.HistoryProvider
    # Must be an abstract class (has abstractmethods or inherits from ABC)
    import abc
    assert (issubclass(cls, abc.ABC) or hasattr(cls, "__abstractmethods__")), (
        "HistoryProvider must be ABC"
    )


def test_history_provider_required_methods():
    import conversation_rag
    cls = conversation_rag.HistoryProvider
    for name in ("iter_sessions_for_cwd", "load_session_meta", "load_events"):
        assert hasattr(cls, name), f"HistoryProvider.{name} missing"


def test_claude_jsonl_history_provider_exists():
    import conversation_rag
    assert hasattr(conversation_rag, "ClaudeJsonlHistoryProvider"), (
        "ClaudeJsonlHistoryProvider missing"
    )
    impl = conversation_rag.ClaudeJsonlHistoryProvider()
    # Must be instantiable (concrete impl)
    assert isinstance(impl, conversation_rag.HistoryProvider)


def test_codex_history_provider_reads_rollout_jsonl(tmp_path):
    import conversation_rag
    assert hasattr(conversation_rag, "CodexHistoryProvider"), (
        "CodexHistoryProvider missing"
    )
    target_cwd = tmp_path / "target"
    target_cwd.mkdir()
    other_cwd = tmp_path / "other"
    other_cwd.mkdir()
    sessions_root = tmp_path / "sessions"
    jsonl = _write_codex_rollout(sessions_root, target_cwd)
    _write_codex_rollout(
        sessions_root,
        other_cwd,
        session_id="019e0000-0000-7000-8000-000000000002",
        assistant_text="other project output",
    )

    impl = conversation_rag.CodexHistoryProvider(root=sessions_root)
    matches = list(impl.iter_sessions_for_cwd(str(target_cwd)))
    assert len(matches) == 1, f"expected one codex session match, got {matches}"
    assert matches[0][0] == "019e0000-0000-7000-8000-000000000001"
    assert matches[0][1] == jsonl

    meta = impl.load_session_meta(jsonl)
    assert meta["id"] == "019e0000-0000-7000-8000-000000000001"
    assert meta["cwd"] == str(target_cwd)

    events = list(impl.load_events(jsonl))
    assistant_events = [ev for ev in events if ev.get("role") == "assistant"]
    assert assistant_events, f"no assistant events normalized: {events}"
    assert assistant_events[0]["cwd"] == str(target_cwd)
    assert "Codex assistant finding" in assistant_events[0]["text"]

    conn = conversation_rag._connect(tmp_path / "rag.db")
    try:
        indexed = conversation_rag.index_one_jsonl(conn, jsonl, force=True, provider=impl)
        assert indexed == 1
        results = conversation_rag.search_history(
            conn,
            "Codex assistant finding",
            project_id=conversation_rag.config.project_id(str(target_cwd)),
        )
        assert results, "provider-backed codex events were not indexed"
        assert results[0]["session_id"] == "019e0000-0000-7000-8000-000000000001"
    finally:
        conn.close()


def test_make_history_provider_dispatches_on_harness(monkeypatch):
    """make_history_provider() returns Claude impl by default, Codex impl
    under codex harness."""
    import conversation_rag

    monkeypatch.setenv("SENTINEL_HARNESS", "claude")
    importlib.reload(sys.modules["config"])
    importlib.reload(conversation_rag)
    p = conversation_rag.make_history_provider()
    assert isinstance(p, conversation_rag.ClaudeJsonlHistoryProvider)

    monkeypatch.setenv("SENTINEL_HARNESS", "codex")
    importlib.reload(sys.modules["config"])
    importlib.reload(conversation_rag)
    p = conversation_rag.make_history_provider()
    assert isinstance(p, conversation_rag.CodexHistoryProvider)

    # Cleanup: snap back to default
    for var in ("SENTINEL_HARNESS",):
        os.environ.pop(var, None)
    importlib.reload(sys.modules["config"])
    importlib.reload(conversation_rag)


def test_make_history_provider_explicit_harness_arg():
    """Explicit arg wins over env."""
    import conversation_rag
    p = conversation_rag.make_history_provider(harness="codex")
    assert isinstance(p, conversation_rag.CodexHistoryProvider)
    p = conversation_rag.make_history_provider(harness="claude")
    assert isinstance(p, conversation_rag.ClaudeJsonlHistoryProvider)


def test_claude_provider_finds_cwd_in_event_lines_not_just_first(tmp_path):
    """Regression guard: real Claude Code transcripts encode `cwd` at the
    event level (each event line carries it), NOT in a session-meta first
    line. Filtering only on line 1 silently misses every real transcript.

    Mirrors what `_partition_by_cwd` already understands.
    """
    import conversation_rag

    root = tmp_path / "claude-projects"
    root.mkdir()
    slug = root / "-tmp-target-cwd"
    slug.mkdir()

    target_cwd = tmp_path / "target_cwd"
    target_cwd.mkdir()

    # Line 1 is a `summary` shape (no cwd). Lines 2+ are events with cwd.
    jsonl = slug / "abcd1234.jsonl"
    jsonl.write_text("\n".join([
        json.dumps({"type": "summary", "content": "hello"}),
        json.dumps({"type": "user", "uuid": "u1", "cwd": str(target_cwd)}),
        json.dumps({"type": "assistant", "uuid": "a1", "cwd": str(target_cwd)}),
    ]) + "\n")

    # Negative-control: a session whose events live at a different cwd.
    other_cwd = tmp_path / "other_cwd"
    other_cwd.mkdir()
    other_slug = root / "-tmp-other-cwd"
    other_slug.mkdir()
    other_jsonl = other_slug / "ffff9999.jsonl"
    other_jsonl.write_text("\n".join([
        json.dumps({"type": "summary"}),
        json.dumps({"type": "user", "cwd": str(other_cwd)}),
    ]) + "\n")

    impl = conversation_rag.ClaudeJsonlHistoryProvider(root=root)
    matches = list(impl.iter_sessions_for_cwd(str(target_cwd)))
    assert len(matches) == 1, (
        f"expected exactly 1 match for {target_cwd}, got {matches}"
    )
    assert matches[0][0] == "abcd1234", f"wrong session_id: {matches[0]}"
    assert matches[0][1] == jsonl, f"wrong jsonl path: {matches[0]}"

    # Negative control: requesting other_cwd returns the OTHER session, not
    # the first one we wrote.
    other_matches = list(impl.iter_sessions_for_cwd(str(other_cwd)))
    assert [m[0] for m in other_matches] == ["ffff9999"], (
        f"negative control failed: {other_matches}"
    )


# ---------- Daemon endpoint gating ----------

def _free_port() -> int:
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _spawn_daemon(env: dict, log_file: Path, sentinel_dir: Path) -> subprocess.Popen:
    fh = log_file.open("w")
    return subprocess.Popen(
        [sys.executable, str(sentinel_dir / "daemon.py")],
        cwd=str(sentinel_dir),
        env=env,
        stdout=fh,
        stderr=subprocess.STDOUT,
        start_new_session=True,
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


@pytest.mark.slow
def test_thinking_blocks_under_codex_use_history_provider(tmp_path):
    """Codex harness history/thinking endpoints return provider-backed data."""
    state = tmp_path / "state"
    state.mkdir()
    home = tmp_path / "home"
    target_cwd = home / "projects" / "codex-fixture"
    target_cwd.mkdir(parents=True)
    _write_codex_rollout(
        home / ".codex" / "sessions",
        target_cwd,
        assistant_text="Codex assistant finding surfaced through the admin endpoint.",
    )
    log_file = tmp_path / "daemon.log"
    port = _free_port()
    (state / "registry.json").write_text(json.dumps({
        str(target_cwd): {"port": port, "watched_at": "2026-05-10T12:00:00Z"}
    }))
    env = {
        **os.environ,
        "HOME": str(home),
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_HOME_DIR": str(SENTINEL_DIR),
        "SENTINEL_STATE_DIR": str(state),
        "SENTINEL_PORT": str(port),
        "AUTORESEARCH_ENABLED": "false",
        "AUTONOMOUS_ENABLED": "false",
    }

    proc = _spawn_daemon(env, log_file, SENTINEL_DIR)
    try:
        for _ in range(40):
            if (state / "daemon-token").exists():
                break
            time.sleep(0.25)
        time.sleep(1.0)
        token = (state / "daemon-token").read_text().strip()
        assert token, f"daemon-token never written. log:\n{log_file.read_text()}"

        # Hit /thinking/blocks
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/thinking/blocks?min_length=1", headers={
            "Authorization": f"Bearer {token}",
        })
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        assert resp.status == 200, (
            f"/thinking/blocks under codex returned {resp.status}, "
            f"expected 200: {body}"
        )
        data = json.loads(body)
        assert data.get("source") == "codex_history_provider", data
        assert data.get("blocks"), f"codex provider returned no blocks: {data}"
        assert "Codex assistant finding" in data["blocks"][0]["text"]

        # Hit /thinking/stats
        conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn2.request("GET", "/thinking/stats", headers={
            "Authorization": f"Bearer {token}",
        })
        resp2 = conn2.getresponse()
        body2 = resp2.read().decode("utf-8")
        assert resp2.status == 200, f"/thinking/stats: {resp2.status}: {body2}"
        data2 = json.loads(body2)
        assert data2.get("source") == "codex_history_provider", data2
        assert data2.get("total_blocks", 0) >= 1, data2
    finally:
        _terminate(proc)


# ---------- thinking_proxy harness-gate comment ----------

def test_thinking_proxy_documents_harness_gate():
    """Per spec §6 Phase 7 step 5, thinking_proxy.py near its __main__
    block must document that it is Claude/Anthropic-only and that any
    auto-launch wiring should gate on SENTINEL_HARNESS == 'claude'."""
    body = (SENTINEL_DIR / "thinking_proxy.py").read_text()
    # Find the __main__ block
    main_idx = body.find("__main__")
    assert main_idx != -1, "thinking_proxy.py has no __main__ block"
    # Window of last 600 chars before __main__ + the block itself
    window_start = max(0, main_idx - 600)
    near_main = body[window_start:main_idx + 200]
    # Must mention SENTINEL_HARNESS or claude-only / anthropic-only
    assert ("SENTINEL_HARNESS" in near_main) or \
           ("Claude/Anthropic-only" in near_main) or \
           ("claude-only" in near_main.lower()) or \
           ("anthropic-only" in near_main.lower()), (
        "thinking_proxy.py __main__ region missing harness-gate comment\n"
        f"window:\n{near_main}"
    )
