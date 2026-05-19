"""Read-only adapter for the substrate model arbiter status feed."""

from __future__ import annotations

from pathlib import Path
import json
import os
import subprocess


DEFAULT_SINCE = "0000-01-01T00:00:00.000Z"
DEFAULT_ORGANIZER_BIN = str(Path.home() / "projects" / "metal-perception-memory-substrate" / "organizer")
DEFAULT_ORGANIZER_CONFIG = str(Path.home() / "projects" / "metal-perception-memory-substrate" / "organizer.yaml")
DEFAULT_MAX_LIMIT = 200


class ModelStatusAdapterError(ValueError):
    pass


def model_status_max_limit() -> int:
    try:
        value = int(os.environ.get("SENTINEL_MODEL_STATUS_MAX_LIMIT", str(DEFAULT_MAX_LIMIT)))
    except ValueError:
        return DEFAULT_MAX_LIMIT
    return max(1, min(value, 1000))


def organizer_bin() -> str:
    return os.environ.get("MODEL_ARBITER_ORGANIZER_BIN") or DEFAULT_ORGANIZER_BIN


def organizer_config() -> str:
    return os.environ.get("MODEL_ARBITER_ORGANIZER_CONFIG") or DEFAULT_ORGANIZER_CONFIG


def build_model_status_command(
    run: str | Path,
    since: str = DEFAULT_SINCE,
    limit: int = 50,
    organizer: str | None = None,
) -> list[str]:
    if limit <= 0:
        raise ModelStatusAdapterError("limit must be positive")
    current_limit = min(limit, model_status_max_limit())
    return [
        organizer or organizer_bin(),
        "--config",
        organizer_config(),
        "model",
        "status",
        "--run",
        str(run),
        "--since",
        since,
        "--limit",
        str(current_limit),
        "--json",
    ]


def fetch_model_status(
    run: str | Path,
    since: str = DEFAULT_SINCE,
    limit: int = 50,
    timeout_seconds: float = 5.0,
) -> dict:
    command = build_model_status_command(run, since=since, limit=limit)
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout_seconds, check=False)
    except OSError as exc:
        raise ModelStatusAdapterError(f"could not execute model status adapter: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ModelStatusAdapterError("model status adapter timed out") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()[:500]
        raise ModelStatusAdapterError(f"model status adapter failed: {detail}")
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise ModelStatusAdapterError("model status adapter returned invalid JSON") from exc
    if payload.get("status") != "model_arbiter.readonly.v1" or payload.get("read_only") is not True:
        raise ModelStatusAdapterError("model status adapter returned an unexpected contract")
    payload["consumer"] = "sentinel"
    payload["adapter"] = "sentinel.model_status"
    return payload
