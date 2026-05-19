"""Stable Sentinel node identity.

Node identity is explicit state, not hostname-derived database state. Hostnames
can change; the event replication contract uses only ``intel`` and ``m5``.
"""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path

import config

VALID_NODE_IDS = {"intel", "m5"}


def infer_node_id() -> str:
    """Best-effort bootstrap inference used only to create the local file."""
    env_node = os.environ.get("SENTINEL_NODE_ID", "").strip().lower()
    if env_node in VALID_NODE_IDS:
        return env_node

    home = str(Path.home())
    host = socket.gethostname().lower()
    if "mergimg0" in home or "mergimg0" in host:
        return "m5"
    return "intel"


def node_identity_path(state_dir: Path | None = None) -> Path:
    base = state_dir or config.STATE_DIR
    return base / "local" / "node_id.json"


def ensure_node_identity(state_dir: Path | None = None) -> dict:
    path = node_identity_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            data = json.loads(path.read_text())
            if data.get("node_id") in VALID_NODE_IDS:
                return data
        except Exception:
            pass

    data = {
        "node_id": infer_node_id(),
        "host": socket.gethostname(),
    }
    path.write_text(json.dumps(data, indent=2) + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return data


def get_node_id(state_dir: Path | None = None) -> str:
    return ensure_node_identity(state_dir)["node_id"]
