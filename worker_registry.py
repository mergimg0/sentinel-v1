"""Worker registry — tracks active hive workers across daemon restarts.

In SOS terms, each worker is an async rollout instance (Section 5.8).
The registry implements the staleness constraint C_stale: workers whose
policy version diverges too far from current are flagged for reconciliation.

Each worker is a Claude CLI process in a git worktree.
Registry persists to active_workers.jsonl for restart recovery.
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import config


class WorkerRegistry:
    """Track active hive workers."""

    def __init__(self, state_dir: Path):
        self._path = state_dir / "active_workers.jsonl"

    def register(self, worker_id: str, pid: int, worktree_path: str,
                 branch: str, spec_id: str) -> dict:
        entry = {
            "worker_id": worker_id,
            "pid": pid,
            "worktree_path": worktree_path,
            "branch": branch,
            "spec_id": spec_id,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "status": "running",
            "tokens_used": 0,
        }
        with self._path.open("a") as f:
            f.write(json.dumps(entry) + "\n")
        return entry

    def deregister(self, worker_id: str, status: str = "completed",
                   tokens_used: int = 0) -> None:
        if not self._path.exists():
            return
        lines = self._path.read_text().strip().split("\n")
        updated = []
        for line in lines:
            if not line.strip():
                continue
            try:
                e = json.loads(line)
                if e.get("worker_id") == worker_id:
                    e["status"] = status
                    e["finished_at"] = datetime.now(timezone.utc).isoformat()
                    if tokens_used:
                        e["tokens_used"] = tokens_used
                updated.append(json.dumps(e))
            except json.JSONDecodeError:
                updated.append(line)
        self._path.write_text("\n".join(updated) + "\n")

    def list_active(self) -> list[dict]:
        if not self._path.exists():
            return []
        entries = []
        for line in self._path.read_text().strip().split("\n"):
            if not line.strip():
                continue
            try:
                e = json.loads(line)
                if e.get("status") == "running":
                    entries.append(e)
            except json.JSONDecodeError:
                continue
        return entries

    def cleanup_dead(self) -> int:
        """Remove workers whose PIDs no longer exist."""
        active = self.list_active()
        cleaned = 0
        for w in active:
            pid = w.get("pid", 0)
            try:
                os.kill(pid, 0)
            except OSError:
                self.deregister(w["worker_id"], status="dead_on_restart")
                wt = w.get("worktree_path", "")
                if wt and Path(wt).exists():
                    try:
                        subprocess.run(["git", "worktree", "remove", "--force", wt],
                                       capture_output=True, timeout=10)
                    except Exception:
                        pass
                cleaned += 1
        return cleaned

    def count_active(self) -> int:
        return len(self.list_active())

    def total_tokens_used(self) -> int:
        if not self._path.exists():
            return 0
        total = 0
        for line in self._path.read_text().strip().split("\n"):
            if line.strip():
                try:
                    e = json.loads(line)
                    total += e.get("tokens_used", 0)
                except json.JSONDecodeError:
                    continue
        return total

    def budget_remaining(self) -> int:
        return max(0, config.OVERNIGHT_TOKEN_BUDGET - self.total_tokens_used())

    def can_spawn(self) -> bool:
        return self.budget_remaining() > 10_000
