"""Read-only adapter for the operational substrate status and feed."""

from __future__ import annotations

from pathlib import Path
import json
import os
import subprocess


DEFAULT_SINCE = "0000-01-01T00:00:00.000Z"
DEFAULT_ORGANIZER_BIN = str(Path.home() / "projects" / "metal-perception-memory-substrate" / "organizer")
DEFAULT_ORGANIZER_CONFIG = str(Path.home() / "projects" / "metal-perception-memory-substrate" / "organizer.yaml")
DEFAULT_MAX_LIMIT = 200


class SubstrateStatusAdapterError(ValueError):
    pass


def substrate_status_max_limit() -> int:
    try:
        value = int(os.environ.get("SENTINEL_SUBSTRATE_STATUS_MAX_LIMIT", str(DEFAULT_MAX_LIMIT)))
    except ValueError:
        return DEFAULT_MAX_LIMIT
    return max(1, min(value, 1000))


def organizer_bin() -> str:
    return os.environ.get("SUBSTRATE_ORGANIZER_BIN") or DEFAULT_ORGANIZER_BIN


def organizer_config() -> str:
    return os.environ.get("SUBSTRATE_ORGANIZER_CONFIG") or DEFAULT_ORGANIZER_CONFIG


def build_substrate_status_command(
    run: str | Path,
    since: str = DEFAULT_SINCE,
    limit: int = 50,
    organizer: str | None = None,
) -> list[str]:
    if limit <= 0:
        raise SubstrateStatusAdapterError("limit must be positive")
    current_limit = min(limit, substrate_status_max_limit())
    return [
        organizer or organizer_bin(),
        "--config",
        organizer_config(),
        "substrate",
        "status",
        "--run",
        str(run),
        "--since",
        since,
        "--limit",
        str(current_limit),
        "--json",
    ]


def build_substrate_feed_command(
    run: str | Path,
    since: str = DEFAULT_SINCE,
    limit: int = 50,
    event_types: list[str] | None = None,
    organizer: str | None = None,
) -> list[str]:
    if limit <= 0:
        raise SubstrateStatusAdapterError("limit must be positive")
    current_limit = min(limit, substrate_status_max_limit())
    command = [
        organizer or organizer_bin(),
        "--config",
        organizer_config(),
        "substrate",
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
            raise SubstrateStatusAdapterError("event type must be a non-empty bounded string")
        command.extend(["--type", event_type])
    return command


def fetch_substrate_status(run: str | Path, since: str = DEFAULT_SINCE, limit: int = 50, timeout_seconds: float = 5.0) -> dict:
    payload = _run_command(build_substrate_status_command(run, since=since, limit=limit), timeout_seconds)
    if payload.get("feed") != "substrate.status.readonly.v1" or payload.get("read_only") is not True or payload.get("writes_performed") is not False:
        raise SubstrateStatusAdapterError("substrate status adapter returned an unexpected contract")
    payload["consumer"] = "sentinel"
    payload["adapter"] = "sentinel.substrate_status"
    return payload


def fetch_substrate_feed(
    run: str | Path,
    since: str = DEFAULT_SINCE,
    limit: int = 50,
    event_types: list[str] | None = None,
    timeout_seconds: float = 5.0,
) -> dict:
    payload = _run_command(build_substrate_feed_command(run, since=since, limit=limit, event_types=event_types), timeout_seconds)
    if payload.get("feed") != "substrate.feed.readonly.v1" or payload.get("read_only") is not True or payload.get("writes_performed") is not False:
        raise SubstrateStatusAdapterError("substrate feed adapter returned an unexpected contract")
    payload["consumer"] = "sentinel"
    payload["adapter"] = "sentinel.substrate_feed"
    return payload


def _run_command(command: list[str], timeout_seconds: float) -> dict:
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout_seconds, check=False)
    except OSError as exc:
        raise SubstrateStatusAdapterError(f"could not execute substrate adapter: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise SubstrateStatusAdapterError("substrate adapter timed out") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()[:500]
        raise SubstrateStatusAdapterError(f"substrate adapter failed: {detail}")
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise SubstrateStatusAdapterError("substrate adapter returned invalid JSON") from exc
