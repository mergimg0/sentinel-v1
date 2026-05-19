"""Shadow registry — worker tracking that survives daemon restarts.

The worker_registry.py persists to active_workers.jsonl but is lost
on daemon restart. This shadow registry detects orphaned workers.

Integration: on daemon startup, diff production vs shadow →
identify orphaned workers → cleanup or resume.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import config

logger = logging.getLogger("sentinel")


@dataclass
class ShadowWorker:
    worker_id: str
    spec_id: str = ""
    worktree_path: str = ""
    started_at: str = ""
    last_heartbeat: str = ""
    status: str = "active"  # active | completed | orphaned | cleaned


class ShadowRegistry:
    """Persistent worker registry that survives daemon restarts.

    Writes to shadow_workers.jsonl in the state directory.
    On restart, compare against worker_registry to find orphans.
    """

    def __init__(self, state_dir: Path | None = None):
        self.state_dir = state_dir or config.STATE_DIR
        self.path = self.state_dir / "shadow_workers.jsonl"

    def register(self, worker_id: str, spec_id: str = "", worktree_path: str = "") -> None:
        """Register a worker in the shadow registry."""
        entry = {
            "worker_id": worker_id,
            "spec_id": spec_id,
            "worktree_path": worktree_path,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "last_heartbeat": datetime.now(timezone.utc).isoformat(),
            "status": "active",
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    def heartbeat(self, worker_id: str) -> None:
        """Update last_heartbeat for a worker."""
        if not self.path.exists():
            return
        lines = self.path.read_text().strip().split("\n")
        for i, line in enumerate(lines):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                if entry.get("worker_id") == worker_id and entry.get("status") == "active":
                    entry["last_heartbeat"] = datetime.now(timezone.utc).isoformat()
                    lines[i] = json.dumps(entry)
                    break
            except json.JSONDecodeError:
                continue
        self.path.write_text("\n".join(lines) + "\n")

    def deregister(self, worker_id: str, status: str = "completed") -> None:
        """Mark worker as completed/cleaned."""
        if not self.path.exists():
            return
        lines = self.path.read_text().strip().split("\n")
        for i, line in enumerate(lines):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                if entry.get("worker_id") == worker_id:
                    entry["status"] = status
                    lines[i] = json.dumps(entry)
                    break
            except json.JSONDecodeError:
                continue
        self.path.write_text("\n".join(lines) + "\n")

    def detect_orphans(self, active_worker_ids: set[str]) -> list[ShadowWorker]:
        """Compare shadow registry against active workers to find orphans.

        Called on daemon restart with the current active worker set.
        Workers in shadow that aren't in active set are orphaned.
        """
        if not self.path.exists():
            return []

        orphans = []
        for line in self.path.read_text().strip().split("\n"):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                if entry.get("status") == "active" and entry.get("worker_id") not in active_worker_ids:
                    orphans.append(ShadowWorker(
                        worker_id=entry["worker_id"],
                        spec_id=entry.get("spec_id", ""),
                        worktree_path=entry.get("worktree_path", ""),
                        started_at=entry.get("started_at", ""),
                        last_heartbeat=entry.get("last_heartbeat", ""),
                        status="orphaned",
                    ))
            except (json.JSONDecodeError, KeyError):
                continue

        return orphans

    def list_active(self) -> list[ShadowWorker]:
        """List all active workers from shadow registry."""
        if not self.path.exists():
            return []
        workers = []
        for line in self.path.read_text().strip().split("\n"):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                if entry.get("status") == "active":
                    workers.append(ShadowWorker(
                        worker_id=entry["worker_id"],
                        spec_id=entry.get("spec_id", ""),
                        worktree_path=entry.get("worktree_path", ""),
                        started_at=entry.get("started_at", ""),
                        last_heartbeat=entry.get("last_heartbeat", ""),
                        status="active",
                    ))
            except (json.JSONDecodeError, KeyError):
                continue
        return workers
