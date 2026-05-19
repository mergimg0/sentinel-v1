"""Append-only audit log for red_team gate verdicts. Per arch-spec §F.5.

Atomic append + fsync of every gate verdict. The log is the durable evidence
for `check_emission_compliance.py` (§F.8) post-hoc audit.

Architectural invariants:
- The GATE writes; the model has no API path.
- One asyncio.Lock per EmissionLog instance; held only across write+fsync.
- Append fsync is per-emission (R2 invariant); P99 ≤ 100µs target.
- File path: `~/.claude/state/sentinel/red_team_emissions/{project_id}.jsonl`.
- Rotation at 64MB (rename + reopen). Old files stay on disk for forensics.
- Mid-write crash: next reader detects truncated trailing line and skips it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import config
from red_team_models import RedTeamBlock

logger = logging.getLogger("sentinel.red_team.emission_log")

# fdatasync is Linux-only; on macOS we fall back to fsync. Resolved at import time.
_fdatasync = getattr(os, "fdatasync", os.fsync)


class EmissionLog:
    """Append-only JSONL log of red_team verdicts. One instance per project file."""

    def __init__(
        self,
        path: Path,
        *,
        fsync: bool = True,
        max_size_bytes: int = 64 * 1024 * 1024,
    ) -> None:
        self._path = path
        self._fsync = fsync
        self._max_size_bytes = max_size_bytes
        self._lock = asyncio.Lock()
        self._seq: int = 0
        # Initialize seq from file if exists
        if path.exists():
            self._seq = self._scan_max_seq()
        path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def path(self) -> Path:
        return self._path

    @property
    def current_seq(self) -> int:
        return self._seq

    def _scan_max_seq(self) -> int:
        """Count valid (newline-terminated) lines for monotonic seq init."""
        if not self._path.exists():
            return 0
        with self._path.open("rb") as f:
            data = f.read()
        # Count complete lines only (last line without \n is truncated, ignore)
        if not data:
            return 0
        if not data.endswith(b"\n"):
            # Drop trailing partial line for seq counting
            data = data[: data.rfind(b"\n") + 1] if b"\n" in data else b""
        return data.count(b"\n")

    async def append_atomic(self, block: RedTeamBlock) -> int:
        """Append a block as a single JSONL line.

        Returns the monotonically-increasing seq number (also bound to
        `block.audit_log_ref` by the caller).

        Failure modes:
          - ENOSPC / EIO: raises OSError; caller handles per gate §F.1 step 6.
          - log size > max_size_bytes: rotates BEFORE this append.
          - mid-write crash: write is single os.write of bytes ending in '\\n';
            partial writes on EOF are detected by readers via missing-newline.

        Postconditions:
          - On success, the JSONL line is durable (fsync'd) before return.
          - `block.audit_log_ref` is set to the returned seq.
        """
        async with self._lock:
            self._seq += 1
            seq = self._seq

            # Bind audit_log_ref to seq before serializing.
            block_with_ref = block.model_copy(update={"audit_log_ref": seq})
            line = block_with_ref.model_dump_json() + "\n"
            line_bytes = line.encode("utf-8")

            # Rotate before write if would-exceed
            if self._path.exists() and (
                self._path.stat().st_size + len(line_bytes) > self._max_size_bytes
            ):
                self._rotate_inline()

            t0 = time.perf_counter_ns()
            # Single open-write-fsync — atomic from a reader's POV
            fd = os.open(
                str(self._path),
                os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                0o644,
            )
            try:
                os.write(fd, line_bytes)
                if self._fsync:
                    try:
                        _fdatasync(fd)
                    except OSError:
                        # FS doesn't support fdatasync; fallback to fsync
                        os.fsync(fd)
            finally:
                os.close(fd)
            elapsed_us = (time.perf_counter_ns() - t0) // 1000
            if elapsed_us > 1000:  # log if exceeds 1ms
                logger.warning(
                    "emission append slow: %dµs (P99 target ≤ 100µs)", elapsed_us
                )
            return seq

    async def read_all(self, *, since_seq: int = 0) -> list[RedTeamBlock]:
        """Read all blocks since seq (for compliance audit).

        Skips truncated lines (no-newline trailing line is ignored).
        Lock NOT held — appenders may be writing concurrently; a partial
        line is detected by missing trailing newline and skipped this pass.
        """
        if not self._path.exists():
            return []
        blocks: list[RedTeamBlock] = []
        seq = 0
        with self._path.open("rb") as f:
            for raw in f:
                if not raw.endswith(b"\n"):
                    # truncated trailing line; skip
                    continue
                seq += 1
                if seq < since_seq:
                    continue
                try:
                    obj = json.loads(raw.decode("utf-8"))
                    blocks.append(RedTeamBlock.model_validate(obj))
                except (json.JSONDecodeError, ValueError) as e:
                    logger.warning(
                        "emission line %d malformed; skipping: %s", seq, e
                    )
                    continue
        return blocks

    async def rotate(self) -> None:
        """Rotate current log to .{timestamp}.bak, open fresh."""
        async with self._lock:
            self._rotate_inline()

    def _rotate_inline(self) -> None:
        """Synchronous rotate; lock must be held by caller."""
        if not self._path.exists():
            return
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        bak_path = self._path.with_suffix(self._path.suffix + f".{ts}.bak")
        os.replace(self._path, bak_path)
        logger.info("rotated emission log: %s -> %s", self._path, bak_path)
        # Reset seq so the new file starts fresh; the rotated bak retains its seqs.
        self._seq = 0


# --- Convenience: synchronous variant for calibration in-process use --------


def make_calibration_emission_log(state_dir: Optional[Path] = None) -> EmissionLog:
    """Factory for the calibration emission log.

    The calibration run is async-driven (gate.verify_sync wraps asyncio.run);
    inside that loop the regular async EmissionLog works correctly. There's no
    need for a separate sync wrapper.
    """
    base = state_dir or (config.STATE_DIR / "red_team_emissions")
    base.mkdir(parents=True, exist_ok=True)
    return EmissionLog(base / "calibration.jsonl", fsync=True)
