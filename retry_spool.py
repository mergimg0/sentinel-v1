"""Local retry spool for shared event writes."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path


class RetrySpool:
    """Append-only local fallback when the event database is unavailable."""

    def __init__(self, state_dir: Path):
        self.local_dir = state_dir / "local"
        self.path = self.local_dir / "retry_spool.jsonl"
        self.acked_path = self.local_dir / "retry_spool.acked.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.touch()
        if not self.acked_path.exists():
            self.acked_path.touch()
        try:
            os.chmod(self.path, 0o600)
            os.chmod(self.acked_path, 0o600)
        except OSError:
            pass

    def append(self, event: dict, error: str) -> None:
        entry = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "error": error[:500],
            "event": event,
        }
        with self.path.open("a") as f:
            f.write(json.dumps(entry, default=str, sort_keys=True) + "\n")

    def read(self, limit: int = 100) -> list[dict]:
        return self._read_all(limit=limit)

    def _read_all(self, limit: int | None = None) -> list[dict]:
        if not self.path.exists():
            return []
        entries: list[dict] = []
        for line in self.path.read_text().splitlines():
            if not line.strip():
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
            if limit is not None and len(entries) >= limit:
                break
        return entries

    def replace_processed(self, processed_count: int, remaining_processed: list[dict]) -> None:
        """Replace the processed prefix while preserving unread entries."""
        all_entries = self._read_all()
        remaining = list(remaining_processed) + all_entries[processed_count:]
        self._write_entries(self.path, remaining)

    def acknowledge(self, entry: dict) -> None:
        ack = {
            "acked_at": datetime.now(timezone.utc).isoformat(),
            "entry": entry,
        }
        with self.acked_path.open("a") as f:
            f.write(json.dumps(ack, default=str, sort_keys=True) + "\n")

    def _write_entries(self, path: Path, entries: list[dict]) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text("".join(json.dumps(e, default=str, sort_keys=True) + "\n" for e in entries))
        tmp.replace(path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
