import subprocess

import pytest

from event_store import EventWriter, canonical_hash
from retry_spool import RetrySpool


def test_canonical_hash_is_deterministic():
    first = canonical_hash("learning_events", {"b": 2, "a": 1})
    second = canonical_hash("learning_events", {"a": 1, "b": 2})
    assert first == second


def test_event_writer_rejects_unsupported_table(tmp_path):
    writer = EventWriter(tmp_path)
    with pytest.raises(ValueError):
        writer.write_event("not_a_table", "event", {})


def test_event_writer_writes_supported_event(monkeypatch, tmp_path):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs["input"]))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setenv("SENTINEL_NODE_ID", "intel")
    monkeypatch.setattr("event_store.subprocess.run", fake_run)

    writer = EventWriter(tmp_path)
    assert writer.write_event(
        "learning_events",
        "learning.append",
        {"content": "x"},
        mode="prompt_forge",
    )
    assert "INSERT INTO learning_events" in calls[0][1]
    assert "ON CONFLICT DO NOTHING" in calls[0][1]


def test_event_writer_spools_and_does_not_raise(monkeypatch, tmp_path):
    def fake_run(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "docker", stderr="db down")

    monkeypatch.setenv("SENTINEL_NODE_ID", "m5")
    monkeypatch.setattr("event_store.subprocess.run", fake_run)

    writer = EventWriter(tmp_path)
    assert writer.write_event("learning_events", "learning.append", {"content": "x"}) is False
    entries = RetrySpool(tmp_path).read()
    assert len(entries) == 1
    assert entries[0]["event"]["table"] == "learning_events"
    assert "db down" in entries[0]["error"]


def test_event_writer_flushes_spool_and_acks(monkeypatch, tmp_path):
    attempts = []

    def failing_run(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "docker", stderr="first failure")

    monkeypatch.setenv("SENTINEL_NODE_ID", "intel")
    monkeypatch.setattr("event_store.subprocess.run", failing_run)
    writer = EventWriter(tmp_path)
    writer.write_event("learning_events", "learning.append", {"content": "x"})

    def successful_run(cmd, **kwargs):
        attempts.append(kwargs["input"])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("event_store.subprocess.run", successful_run)
    result = writer.flush_spool(limit=100)
    assert result == {"attempted": 1, "acked": 1, "failed": 0}
    assert attempts
    assert RetrySpool(tmp_path).read() == []
    assert (tmp_path / "local" / "retry_spool.acked.jsonl").read_text().strip()


def test_retry_spool_preserves_unread_tail(tmp_path):
    spool = RetrySpool(tmp_path)
    for idx in range(3):
        spool.append({"idx": idx}, "x" * 700)
    entries = spool.read(limit=2)
    assert len(entries) == 2
    assert len(entries[0]["error"]) == 500
    spool.replace_processed(2, [entries[1]])
    remaining = spool.read(limit=10)
    assert [entry["event"]["idx"] for entry in remaining] == [1, 2]
