from pathlib import Path

import pytest

from background_policy import BackgroundPolicy, CoordinatorConfig
from control_sql import ControlSqlClient, resolve_docker


def _policy(tmp_path: Path, *, enabled: bool = True, coordinator_type: str = "postgres") -> BackgroundPolicy:
    password = tmp_path / "pgpass"
    password.write_text("secret-pass\n")
    return BackgroundPolicy(
        node_id="m5",
        harness="codex",
        coordinator=CoordinatorConfig(
            type=coordinator_type,
            service="cc-postgres-intel.tail1a330d.ts.net",
            database="continuous_claude",
            user="cc_app",
            password_file=str(password),
            docker_container="continuous-claude-postgres",
        ),
        enabled=enabled,
    )


def test_control_sql_uses_active_coordinator_host(tmp_path, monkeypatch):
    calls = []

    def fake_run(args, input, text, capture_output, timeout, check, env):
        calls.append((args, input, env))

        class Result:
            stdout = "ok\n"

        return Result()

    monkeypatch.setattr("subprocess.run", fake_run)

    client = ControlSqlClient(policy=_policy(tmp_path), docker="/usr/local/bin/docker")
    out = client.psql("select 1;")

    assert out == "ok\n"
    args, sql, env = calls[0]
    assert args[:6] == [
        "/usr/local/bin/docker",
        "exec",
        "-i",
        "-e",
        "PGPASSWORD",
        "continuous-claude-postgres",
    ]
    assert args[args.index("-h") + 1] == "cc-postgres-intel.tail1a330d.ts.net"
    assert args[args.index("-U") + 1] == "cc_app"
    assert args[args.index("-d") + 1] == "continuous_claude"
    assert "-At" in args
    assert sql == "select 1;"
    assert env["PGPASSWORD"] == "secret-pass"


def test_control_sql_preserves_field_separator(tmp_path, monkeypatch):
    calls = []

    def fake_run(args, input, text, capture_output, timeout, check, env):
        calls.append(args)

        class Result:
            stdout = "t\tunit\n"

        return Result()

    monkeypatch.setattr("subprocess.run", fake_run)

    client = ControlSqlClient(policy=_policy(tmp_path), docker="/usr/local/bin/docker")
    assert client.psql("select true;", field_separator="\t") == "t\tunit\n"
    args = calls[0]
    assert args[args.index("-F") + 1] == "\t"


def test_control_sql_fails_closed_when_password_file_missing(tmp_path):
    policy = BackgroundPolicy(
        node_id="m5",
        harness="codex",
        coordinator=CoordinatorConfig(password_file=str(tmp_path / "missing")),
        enabled=True,
    )
    client = ControlSqlClient(policy=policy, docker="/usr/local/bin/docker")

    with pytest.raises(FileNotFoundError):
        client.psql("select 1;")


def test_control_sql_rejects_unsupported_backend(tmp_path):
    client = ControlSqlClient(policy=_policy(tmp_path, coordinator_type="sqlite"), docker="/usr/local/bin/docker")

    with pytest.raises(RuntimeError, match="unsupported coordinator backend"):
        client.psql("select 1;")


def test_control_sql_rejects_disabled_policy(tmp_path):
    client = ControlSqlClient(policy=_policy(tmp_path, enabled=False), docker="/usr/local/bin/docker")

    with pytest.raises(RuntimeError, match="control-plane policy disabled"):
        client.psql("select 1;")


def test_resolve_docker_prefers_absolute_path():
    assert resolve_docker("/custom/docker") == "/custom/docker"


def test_resolve_docker_uses_path_lookup(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda command: "/bin/docker" if command == "docker" else None)
    assert resolve_docker("docker") == "/bin/docker"
