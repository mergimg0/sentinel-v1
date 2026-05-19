import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

import config
import daemon
from model_status_adapter import build_model_status_command, fetch_model_status


def _fake_organizer(path: Path) -> Path:
    path.write_text(
        """#!/usr/bin/env python3
import json
import sys
payload = {
    "schema_version": 1,
    "status": "model_arbiter.readonly.v1",
    "run": sys.argv[sys.argv.index("--run") + 1],
    "since": sys.argv[sys.argv.index("--since") + 1],
    "limit": int(sys.argv[sys.argv.index("--limit") + 1]),
    "read_only": True,
    "writes_performed": False,
    "decisions": [],
    "invocations": [],
    "escalations": [],
    "violations": [],
}
print(json.dumps(payload))
""",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def test_build_model_status_command_is_allowlisted(monkeypatch):
    monkeypatch.setenv("SENTINEL_MODEL_STATUS_MAX_LIMIT", "25")
    monkeypatch.setenv("MODEL_ARBITER_ORGANIZER_CONFIG", "/tmp/organizer.yaml")

    command = build_model_status_command(
        "/tmp/run",
        since="2026-05-07T12:00:00.000Z",
        limit=500,
        organizer="/tmp/organizer",
    )

    assert command[:4] == ["/tmp/organizer", "--config", "/tmp/organizer.yaml", "model"]
    assert command[4] == "status"
    assert command[command.index("--limit") + 1] == "25"
    assert "--json" in command
    assert "route" not in command
    assert "invoke" not in command
    assert "escalate" not in command


def test_fetch_model_status_adds_sentinel_consumer(tmp_path, monkeypatch):
    fake = _fake_organizer(tmp_path / "organizer")
    monkeypatch.setenv("MODEL_ARBITER_ORGANIZER_BIN", str(fake))

    payload = fetch_model_status("/tmp/run", limit=10)

    assert payload["status"] == "model_arbiter.readonly.v1"
    assert payload["consumer"] == "sentinel"
    assert payload["adapter"] == "sentinel.model_status"
    assert payload["read_only"] is True
    assert payload["writes_performed"] is False


@pytest.mark.asyncio
async def test_model_status_endpoint_does_not_write_sentinel_queues(tmp_path, monkeypatch):
    fake = _fake_organizer(tmp_path / "organizer")
    monkeypatch.setenv("MODEL_ARBITER_ORGANIZER_BIN", str(fake))
    monkeypatch.setattr(config, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(config, "PROJECTS_DIR", tmp_path / "state" / "projects")
    monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "state" / "registry.json")
    (tmp_path / "state" / "registry.json").parent.mkdir(parents=True)
    (tmp_path / "state" / "registry.json").write_text(json.dumps({}), encoding="utf-8")
    app = daemon.create_app(state_dir=tmp_path / "state")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/model/status", params={"run": "/tmp/run", "limit": "10"})

    assert response.status_code == 200
    assert response.json()["consumer"] == "sentinel"
    event_log = tmp_path / "state" / "event_log.jsonl"
    assert event_log.exists()
    assert event_log.read_text(encoding="utf-8") == ""
    for events_file in (tmp_path / "state" / "modes").glob("*/events.jsonl"):
        assert events_file.read_text(encoding="utf-8") == ""
