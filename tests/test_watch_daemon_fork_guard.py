"""Regression tests for Sentinel watch/daemon fork-storm hardening."""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import subprocess
from pathlib import Path


SENTINEL_DIR = Path(__file__).resolve().parents[1]
DAEMON_SH = SENTINEL_DIR / "lib" / "daemon.sh"
WATCH_SH = SENTINEL_DIR / "lib" / "watch.sh"
START_SH = SENTINEL_DIR / "start.sh"
DAEMON_PY = SENTINEL_DIR / "daemon.py"
CODEX_HELPER = (
    Path.home()
    / ".codex"
    / "plugins"
    / "cache"
    / "local-sentinel"
    / "sentinel"
    / "local"
    / "scripts"
    / "sentinel_codex.py"
)
CODEX_HELPER_SOURCE = (
    Path.home()
    / ".codex"
    / "local-marketplaces"
    / "sentinel"
    / "plugins"
    / "sentinel"
    / "scripts"
    / "sentinel_codex.py"
)


def _run_bash(script: str, *, env: dict[str, str], timeout: int = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _load_codex_helper():
    spec = importlib.util.spec_from_file_location("sentinel_codex_test", CODEX_HELPER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_start_daemon_has_no_watch_refresh_call():
    daemon_body = DAEMON_SH.read_text()
    start_body = START_SH.read_text()

    assert "start.sh\" watch" not in daemon_body
    assert "start.sh watch" not in daemon_body
    assert "refresh_registered_project_hooks" not in daemon_body

    daemon_case = start_body[start_body.find("    daemon)") : start_body.find("    watch)")]
    assert "refresh_registered_project_hooks" not in daemon_case
    assert "watch_project" not in daemon_case


def test_daemon_token_persists_across_normal_restarts():
    body = DAEMON_PY.read_text()
    assert "Reusing existing auth token" in body
    assert "token_path.unlink" not in body


def test_refresh_mode_watch_project_does_not_start_daemon_and_handles_spaces(tmp_path):
    state = tmp_path / "state root"
    project = tmp_path / "project with spaces"
    state.mkdir()
    project.mkdir()
    (state / "daemon-token").write_text("token-codex-test")

    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_HOME_DIR": str(SENTINEL_DIR),
        "SENTINEL_STATE_DIR": str(state),
        "SENTINEL_PORT": "9101",
        "SENTINEL_REFRESHING_HOOKS": "1",
    }
    script = (
        f"source {shlex.quote(str(DAEMON_SH))}\n"
        "start_daemon() { echo START_DAEMON_CALLED; return 99; }\n"
        f"source {shlex.quote(str(WATCH_SH))}\n"
        f"watch_project {shlex.quote(str(project))} --force\n"
    )

    result = _run_bash(script, env=env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert "START_DAEMON_CALLED" not in result.stdout

    settings = json.loads((project / ".claude" / "settings.json").read_text())
    assert set(settings["hooks"]) == {"UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"}

    registry = json.loads((state / "registry.json").read_text())
    assert registry[str(project)]["port"] == 9101
    assert registry[str(project)]["harness"] == "codex"


def _settings_hook_urls(settings: dict, event_type: str) -> list[str]:
    return [
        hook["url"]
        for entry in settings.get("hooks", {}).get(event_type, [])
        for hook in entry.get("hooks", [])
    ]


def test_same_harness_owned_hooks_are_updated_idempotently(tmp_path):
    state = tmp_path / "state"
    project = tmp_path / "project"
    claude_dir = project / ".claude"
    state.mkdir()
    claude_dir.mkdir(parents=True)
    (state / "daemon-token").write_text("token-new")
    (claude_dir / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [
                        {
                            "hooks": [
                                {
                                    "type": "http",
                                    "url": (
                                        "http://127.0.0.1:9101/hook/user_prompt?"
                                        "_token=token-old&sentinel=1&sentinel_harness=codex"
                                        "&sentinel_port=9101&sentinel_version=1"
                                    ),
                                    "timeout": 5,
                                }
                            ]
                        }
                    ]
                }
            }
        )
    )

    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_HOME_DIR": str(SENTINEL_DIR),
        "SENTINEL_STATE_DIR": str(state),
        "SENTINEL_PORT": "9101",
        "SENTINEL_REFRESHING_HOOKS": "1",
    }
    script = (
        f"source {shlex.quote(str(DAEMON_SH))}\n"
        f"source {shlex.quote(str(WATCH_SH))}\n"
        f"watch_project {shlex.quote(str(project))} --force\n"
        f"watch_project {shlex.quote(str(project))} --force\n"
    )

    result = _run_bash(script, env=env)

    assert result.returncode == 0, result.stderr + result.stdout
    settings = json.loads((claude_dir / "settings.json").read_text())
    for event_type in ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"):
        urls = _settings_hook_urls(settings, event_type)
        assert len(urls) == 1, f"{event_type} duplicated: {urls}"
        assert "_token=token-new" in urls[0]
        assert "sentinel=1" in urls[0]
        assert "sentinel_harness=codex" in urls[0]
        assert "sentinel_port=9101" in urls[0]
        assert "sentinel_version=1" in urls[0]


def test_other_harness_owned_hooks_are_preserved_and_do_not_block(tmp_path):
    state = tmp_path / "state"
    project = tmp_path / "project"
    claude_dir = project / ".claude"
    state.mkdir()
    claude_dir.mkdir(parents=True)
    (state / "daemon-token").write_text("token-codex-test")
    (claude_dir / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [
                        {
                            "hooks": [
                                {
                                    "type": "http",
                                    "url": (
                                        "http://127.0.0.1:9100/hook/user_prompt?"
                                        "_token=claude&sentinel=1&sentinel_harness=claude"
                                        "&sentinel_port=9100&sentinel_version=1"
                                    ),
                                    "timeout": 5,
                                }
                            ]
                        }
                    ]
                }
            }
        )
    )

    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_HOME_DIR": str(SENTINEL_DIR),
        "SENTINEL_STATE_DIR": str(state),
        "SENTINEL_PORT": "9101",
        "SENTINEL_REFRESHING_HOOKS": "1",
    }
    script = (
        f"source {shlex.quote(str(DAEMON_SH))}\n"
        f"source {shlex.quote(str(WATCH_SH))}\n"
        f"watch_project {shlex.quote(str(project))} --force\n"
    )

    result = _run_bash(script, env=env)

    assert result.returncode == 0, result.stderr + result.stdout
    settings = json.loads((claude_dir / "settings.json").read_text())
    urls = _settings_hook_urls(settings, "UserPromptSubmit")
    assert any("sentinel_harness=claude" in url and "sentinel_port=9100" in url for url in urls)
    assert any("sentinel_harness=codex" in url and "sentinel_port=9101" in url for url in urls)
    registry = json.loads((state / "registry.json").read_text())
    assert registry[str(project)]["port"] == 9101
    assert registry[str(project)]["harness"] == "codex"


def test_legacy_other_harness_hooks_are_preserved_and_do_not_block(tmp_path):
    """Pairling compatibility rule: exact unmarked 9100 Sentinel hooks stay
    intact while Codex adds marked 9101 hooks beside them."""
    state = tmp_path / "state"
    project = tmp_path / "project"
    claude_dir = project / ".claude"
    state.mkdir()
    claude_dir.mkdir(parents=True)
    (state / "daemon-token").write_text("token-codex-test")
    legacy_url = "http://127.0.0.1:9100/hook/user_prompt?_token=claude"
    (claude_dir / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [
                        {
                            "hooks": [
                                {
                                    "type": "http",
                                    "url": legacy_url,
                                    "timeout": 5,
                                }
                            ]
                        }
                    ]
                }
            }
        )
    )

    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_HOME_DIR": str(SENTINEL_DIR),
        "SENTINEL_STATE_DIR": str(state),
        "SENTINEL_PORT": "9101",
        "SENTINEL_REFRESHING_HOOKS": "1",
    }
    script = (
        f"source {shlex.quote(str(DAEMON_SH))}\n"
        f"source {shlex.quote(str(WATCH_SH))}\n"
        f"watch_project {shlex.quote(str(project))} --force\n"
    )

    result = _run_bash(script, env=env)

    assert result.returncode == 0, result.stderr + result.stdout
    settings = json.loads((claude_dir / "settings.json").read_text())
    urls = _settings_hook_urls(settings, "UserPromptSubmit")
    assert legacy_url in urls
    assert any("sentinel_harness=codex" in url and "sentinel_port=9101" in url for url in urls)


def test_legacy_same_harness_hooks_are_migrated_to_owned_marker(tmp_path):
    state = tmp_path / "state"
    project = tmp_path / "project"
    claude_dir = project / ".claude"
    state.mkdir()
    claude_dir.mkdir(parents=True)
    (state / "daemon-token").write_text("token-codex-test")
    legacy_url = "http://127.0.0.1:9101/hook/user_prompt?_token=old-codex"
    (claude_dir / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [
                        {
                            "hooks": [
                                {
                                    "type": "http",
                                    "url": legacy_url,
                                    "timeout": 5,
                                }
                            ]
                        }
                    ]
                }
            }
        )
    )

    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_HOME_DIR": str(SENTINEL_DIR),
        "SENTINEL_STATE_DIR": str(state),
        "SENTINEL_PORT": "9101",
        "SENTINEL_REFRESHING_HOOKS": "1",
    }
    script = (
        f"source {shlex.quote(str(DAEMON_SH))}\n"
        f"source {shlex.quote(str(WATCH_SH))}\n"
        f"watch_project {shlex.quote(str(project))} --force\n"
    )

    result = _run_bash(script, env=env)

    assert result.returncode == 0, result.stderr + result.stdout
    settings = json.loads((claude_dir / "settings.json").read_text())
    urls = _settings_hook_urls(settings, "UserPromptSubmit")
    assert legacy_url not in urls
    assert len(urls) == 1
    assert "_token=token-codex-test" in urls[0]
    assert "sentinel_harness=codex" in urls[0]


def test_unowned_mixed_user_hook_blocks_destructive_overwrite(tmp_path):
    state = tmp_path / "state"
    project = tmp_path / "project"
    claude_dir = project / ".claude"
    state.mkdir()
    claude_dir.mkdir(parents=True)
    (state / "daemon-token").write_text("token-codex-test")
    settings_before = {
        "hooks": {
            "UserPromptSubmit": [
                {
                    "hooks": [
                        {
                            "type": "http",
                            "url": "http://127.0.0.1:9101/hook/user_prompt?_token=user-owned",
                            "timeout": 5,
                        },
                        {
                            "type": "http",
                            "url": "http://127.0.0.1:8123/user-hook",
                            "timeout": 5,
                        },
                    ]
                }
            ]
        }
    }
    (claude_dir / "settings.json").write_text(json.dumps(settings_before))

    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_HOME_DIR": str(SENTINEL_DIR),
        "SENTINEL_STATE_DIR": str(state),
        "SENTINEL_PORT": "9101",
        "SENTINEL_REFRESHING_HOOKS": "1",
    }
    script = (
        f"source {shlex.quote(str(DAEMON_SH))}\n"
        f"source {shlex.quote(str(WATCH_SH))}\n"
        f"watch_project {shlex.quote(str(project))} --force\n"
    )

    result = _run_bash(script, env=env)

    assert result.returncode == 73
    assert "not safely Sentinel-owned" in result.stderr
    assert json.loads((claude_dir / "settings.json").read_text()) == settings_before
    assert not (state / "registry.json").exists()


def test_unwatch_preserves_other_harness_owned_hooks(tmp_path):
    state = tmp_path / "state"
    project = tmp_path / "project"
    claude_dir = project / ".claude"
    state.mkdir()
    claude_dir.mkdir(parents=True)
    (state / "daemon-token").write_text("token-codex-test")
    (state / "registry.json").write_text(json.dumps({str(project): {"port": 9101}}))
    claude_url = (
        "http://127.0.0.1:9100/hook/user_prompt?"
        "_token=claude&sentinel=1&sentinel_harness=claude"
        "&sentinel_port=9100&sentinel_version=1"
    )
    codex_url = (
        "http://127.0.0.1:9101/hook/user_prompt?"
        "_token=codex&sentinel=1&sentinel_harness=codex"
        "&sentinel_port=9101&sentinel_version=1"
    )
    (claude_dir / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [
                        {"hooks": [{"type": "http", "url": claude_url, "timeout": 5}]},
                        {"hooks": [{"type": "http", "url": codex_url, "timeout": 5}]},
                    ]
                }
            }
        )
    )

    env = {
        **os.environ,
        "SENTINEL_HARNESS": "codex",
        "SENTINEL_HOME_DIR": str(SENTINEL_DIR),
        "SENTINEL_STATE_DIR": str(state),
        "SENTINEL_PORT": "9101",
    }
    script = (
        f"source {shlex.quote(str(DAEMON_SH))}\n"
        f"source {shlex.quote(str(WATCH_SH))}\n"
        f"unwatch_project {shlex.quote(str(project))}\n"
    )

    result = _run_bash(script, env=env)

    assert result.returncode == 0, result.stderr + result.stdout
    settings = json.loads((claude_dir / "settings.json").read_text())
    urls = _settings_hook_urls(settings, "UserPromptSubmit")
    assert claude_url in urls
    assert codex_url not in urls


def test_codex_helper_forces_defaults_over_contaminated_parent_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SENTINEL_HARNESS", "claude")
    monkeypatch.setenv("SENTINEL_STATE_DIR", str(tmp_path / "wrong-state"))
    monkeypatch.setenv("SENTINEL_PORT", "9100")

    module = _load_codex_helper()
    args = module.build_parser().parse_args(["status"])
    module.configure_overrides(args)

    env = module.codex_env()

    assert env["SENTINEL_HARNESS"] == "codex"
    assert env["SENTINEL_STATE_DIR"] == str(Path.home() / ".codex" / "state" / "sentinel")
    assert env["SENTINEL_PORT"] == "9101"


def test_codex_helper_allows_explicit_advanced_overrides(tmp_path):
    module = _load_codex_helper()
    override_state = tmp_path / "advanced-state"
    args = module.build_parser().parse_args(
        ["--port", "9123", "--state-dir", str(override_state), "status"]
    )
    module.configure_overrides(args)

    env = module.codex_env()

    assert env["SENTINEL_HARNESS"] == "codex"
    assert env["SENTINEL_STATE_DIR"] == str(override_state)
    assert env["SENTINEL_PORT"] == "9123"


def test_codex_helper_copies_stay_in_sync():
    assert CODEX_HELPER.read_text() == CODEX_HELPER_SOURCE.read_text()


def test_non_daemon_pid_is_not_treated_as_sentinel_daemon(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    env = {
        **os.environ,
        "SENTINEL_HARNESS": "claude",
        "SENTINEL_HOME_DIR": str(SENTINEL_DIR),
        "SENTINEL_STATE_DIR": str(state),
        "SENTINEL_PORT": "9100",
    }
    script = (
        f"source {shlex.quote(str(DAEMON_SH))}\n"
        "_sentinel_is_daemon_pid $$ && echo BAD || echo OK\n"
    )

    result = _run_bash(script, env=env)

    assert result.returncode == 0
    assert result.stdout.strip() == "OK"
