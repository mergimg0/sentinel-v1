import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

import config
import daemon
from substrate_status_adapter import (
    build_substrate_feed_command,
    build_substrate_status_command,
    fetch_substrate_feed,
    fetch_substrate_status,
)


def _fake_organizer(path: Path) -> Path:
    path.write_text(
        """#!/usr/bin/env python3
import json
import sys
mode = sys.argv[sys.argv.index("substrate") + 1]
payload = {
    "schema_version": 1,
    "feed": f"substrate.{mode if mode == 'feed' else 'status'}.readonly.v1",
    "producer": "metal-perception-memory-substrate",
    "run": sys.argv[sys.argv.index("--run") + 1],
    "since": sys.argv[sys.argv.index("--since") + 1],
    "limit": int(sys.argv[sys.argv.index("--limit") + 1]),
    "attention": [],
    "read_only": True,
    "writes_performed": False,
}
if mode == "feed":
    payload.update({"event_count": 0, "events": [], "high_watermark": None})
else:
    payload.update({"workstate": {"event_count": 0}, "maintainer": {"counts": {}}, "memory": {"episode_count": 0}, "model": {"decisions": []}, "safety": {}})
print(json.dumps(payload))
""",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def test_build_substrate_commands_are_allowlisted(monkeypatch):
    monkeypatch.setenv("SENTINEL_SUBSTRATE_STATUS_MAX_LIMIT", "25")
    monkeypatch.setenv("SUBSTRATE_ORGANIZER_CONFIG", "/tmp/organizer.yaml")

    status_command = build_substrate_status_command(
        "/tmp/run",
        since="2026-05-07T12:00:00.000Z",
        limit=500,
        organizer="/tmp/organizer",
    )
    feed_command = build_substrate_feed_command(
        "/tmp/run",
        since="2026-05-07T12:00:00.000Z",
        limit=500,
        event_types=["worker.stale"],
        organizer="/tmp/organizer",
    )

    assert status_command[:5] == ["/tmp/organizer", "--config", "/tmp/organizer.yaml", "substrate", "status"]
    assert feed_command[:5] == ["/tmp/organizer", "--config", "/tmp/organizer.yaml", "substrate", "feed"]
    assert status_command[status_command.index("--limit") + 1] == "25"
    assert feed_command[feed_command.index("--limit") + 1] == "25"
    for forbidden in ["run-once", "loop", "apply-approved", "rollback", "invoke", "escalate"]:
        assert forbidden not in status_command
        assert forbidden not in feed_command


def test_fetch_substrate_payloads_add_sentinel_consumer(tmp_path, monkeypatch):
    fake = _fake_organizer(tmp_path / "organizer")
    monkeypatch.setenv("SUBSTRATE_ORGANIZER_BIN", str(fake))

    status = fetch_substrate_status("/tmp/run", limit=10)
    feed = fetch_substrate_feed("/tmp/run", limit=10)

    assert status["feed"] == "substrate.status.readonly.v1"
    assert status["consumer"] == "sentinel"
    assert status["adapter"] == "sentinel.substrate_status"
    assert feed["feed"] == "substrate.feed.readonly.v1"
    assert feed["consumer"] == "sentinel"
    assert feed["adapter"] == "sentinel.substrate_feed"
    assert status["read_only"] is True
    assert status["writes_performed"] is False
    assert feed["read_only"] is True
    assert feed["writes_performed"] is False


@pytest.mark.asyncio
async def test_substrate_endpoints_do_not_write_sentinel_queues(tmp_path, monkeypatch):
    fake = _fake_organizer(tmp_path / "organizer")
    monkeypatch.setenv("SUBSTRATE_ORGANIZER_BIN", str(fake))
    monkeypatch.setattr(config, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(config, "PROJECTS_DIR", tmp_path / "state" / "projects")
    monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "state" / "registry.json")
    (tmp_path / "state" / "registry.json").parent.mkdir(parents=True)
    (tmp_path / "state" / "registry.json").write_text(json.dumps({}), encoding="utf-8")
    app = daemon.create_app(state_dir=tmp_path / "state")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        status_response = await client.get("/substrate/status", params={"run": "/tmp/run", "limit": "10"})
        feed_response = await client.get("/substrate/feed", params={"run": "/tmp/run", "limit": "10", "type": "worker.stale"})

    assert status_response.status_code == 200
    assert feed_response.status_code == 200
    assert status_response.json()["consumer"] == "sentinel"
    assert feed_response.json()["consumer"] == "sentinel"
    event_log = tmp_path / "state" / "event_log.jsonl"
    assert event_log.exists()
    assert event_log.read_text(encoding="utf-8") == ""
    for events_file in (tmp_path / "state" / "modes").glob("*/events.jsonl"):
        assert events_file.read_text(encoding="utf-8") == ""
