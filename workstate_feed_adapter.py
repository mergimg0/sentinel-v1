"""Read-only adapter for the substrate workstate feed."""

from __future__ import annotations

from pathlib import Path
import json
import os
import subprocess


DEFAULT_SINCE = "0000-01-01T00:00:00.000Z"
DEFAULT_ORGANIZER_BIN = str(Path.home() / "projects" / "metal-perception-memory-substrate" / "organizer")
DEFAULT_ORGANIZER_CONFIG = str(Path.home() / "projects" / "metal-perception-memory-substrate" / "organizer.yaml")
DEFAULT_MAX_LIMIT = 200


class WorkstateFeedAdapterError(ValueError):
    pass


def workstate_feed_max_limit() -> int:
    try:
        value = int(os.environ.get("SENTINEL_WORKSTATE_FEED_MAX_LIMIT", str(DEFAULT_MAX_LIMIT)))
    except ValueError:
        return DEFAULT_MAX_LIMIT
    return max(1, min(value, 1000))


def organizer_bin() -> str:
    return os.environ.get("WORKSTATE_ORGANIZER_BIN") or DEFAULT_ORGANIZER_BIN


def organizer_config() -> str:
    return os.environ.get("WORKSTATE_ORGANIZER_CONFIG") or DEFAULT_ORGANIZER_CONFIG


def build_workstate_feed_command(
    run: str | Path,
    since: str = DEFAULT_SINCE,
    limit: int = 50,
    event_types: list[str] | None = None,
    organizer: str | None = None,
) -> list[str]:
    if limit <= 0:
        raise WorkstateFeedAdapterError("limit must be positive")
    current_limit = min(limit, workstate_feed_max_limit())
    command = [
        organizer or organizer_bin(),
        "--config",
        organizer_config(),
        "workstate",
        "feed",
        "--run",
        str(run),
        "--since",
        since,
        "--limit",
        str(current_limit),
        "--json",
    ]
    for event_type in event_types or []:
        if not event_type or len(event_type) > 120:
            raise WorkstateFeedAdapterError("event type must be a non-empty bounded string")
        command.extend(["--type", event_type])
    return command


def fetch_workstate_feed(
    run: str | Path,
    since: str = DEFAULT_SINCE,
    limit: int = 50,
    event_types: list[str] | None = None,
    timeout_seconds: float = 5.0,
) -> dict:
    command = build_workstate_feed_command(run, since=since, limit=limit, event_types=event_types)
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout_seconds, check=False)
    except OSError as exc:
        raise WorkstateFeedAdapterError(f"could not execute workstate feed adapter: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise WorkstateFeedAdapterError("workstate feed adapter timed out") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()[:500]
        raise WorkstateFeedAdapterError(f"workstate feed adapter failed: {detail}")
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise WorkstateFeedAdapterError("workstate feed adapter returned invalid JSON") from exc
    if payload.get("feed") != "workstate.readonly.v1" or payload.get("read_only") is not True:
        raise WorkstateFeedAdapterError("workstate feed adapter returned an unexpected contract")
    payload["consumer"] = "sentinel"
    payload["adapter"] = "sentinel.workstate_feed"
    return payload
