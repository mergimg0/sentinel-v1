"""State manager — file I/O, session context, event routing."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger("sentinel")

import config
from models import SentinelEvent, Insight, SOSState


class StateManager:
    """Manages all Sentinel state files."""

    def __init__(self, state_dir: Optional[Path] = None):
        self.state_dir = state_dir or config.STATE_DIR
        self._ensure_dirs()
        self._turn_count = 0
        self._files_touched: list[str] = []
        self._recent_prompts: list[dict] = []
        self._recent_tools: list[dict] = []
        self._file_content_cache: dict[str, str] = {}
        self._file_cache_order: list[str] = []  # LRU tracking
        self._queue_depth_cache: dict[str, int] = {}  # mode -> line count (O(1) after init)
        self._event_writer = None

    def _ensure_dirs(self) -> None:
        import os

        self.state_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(str(self.state_dir), 0o700)  # R2: owner-only directory access
        modes_parent = self.state_dir / "modes"
        modes_parent.mkdir(parents=True, exist_ok=True)
        os.chmod(str(modes_parent), 0o700)  # R2
        for mode in config.ALL_MODES:
            mode_dir = self.state_dir / "modes" / mode
            mode_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(str(mode_dir), 0o700)  # R2
            cl = mode_dir / "context_library.jsonl"
            if not cl.exists():
                cl.touch()
            os.chmod(str(cl), 0o600)  # R2: owner-only file access
            ev = mode_dir / "events.jsonl"
            if not ev.exists():
                ev.touch()
            os.chmod(str(ev), 0o600)  # R2: prevent event queue injection
        el = self.state_dir / "event_log.jsonl"
        if not el.exists():
            el.touch()
        os.chmod(str(el), 0o600)  # R2
        grpo_dir = self.state_dir / "grpo"
        grpo_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(str(grpo_dir), 0o700)  # R2
        local_dir = self.state_dir / "local"
        local_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(str(local_dir), 0o700)
        materialized_dir = self.state_dir / "materialized"
        materialized_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(str(materialized_dir), 0o700)

    def _shared_events(self):
        if self._event_writer is None:
            from event_store import EventWriter
            self._event_writer = EventWriter(self.state_dir)
        return self._event_writer

    # --- Session Signal (Layer 0) ---

    def update_signal(
        self,
        session_id: str,
        working_dir: str,
        current_file: str = "",
        turn_count: int = 0,
    ) -> None:
        signal = {
            "active": True,
            "session_id": session_id,
            "working_dir": working_dir,
            "current_file": current_file,
            "turn_count": turn_count,
            "last_event_ts": datetime.now(timezone.utc).isoformat(),
        }
        self._atomic_write(self.state_dir / "session_signal.json", signal)

    def read_signal(self) -> dict:
        path = self.state_dir / "session_signal.json"
        if not path.exists():
            return {"active": False}
        return json.loads(path.read_text())

    # --- Event Routing ---

    def route_event(self, event: SentinelEvent) -> None:
        """Write event to mode queues with backpressure.

        Modes with queue depth > BACKPRESSURE_THRESHOLD are skipped.
        Events resume when the mode consumes and depth drops.
        Uses cached queue depth (O(1)) instead of reading entire files.
        """
        line = event.model_dump_json() + "\n"
        for mode in config.ALL_MODES:
            depth = self.queue_depth(mode)
            if depth > config.BACKPRESSURE_THRESHOLD:
                continue
            events_file = self.state_dir / "modes" / mode / "events.jsonl"
            with events_file.open("a") as f:
                f.write(line)
            self._queue_depth_cache[mode] = depth + 1

    # --- Session Context (Layer 1) ---

    def update_context(self, event: SentinelEvent) -> None:
        """Update session context from an incoming event."""
        if event.event_type == "user_prompt":
            self._turn_count += 1
            prompt_text = event.payload.get("prompt", "")
            self._recent_prompts.append({
                "turn": self._turn_count,
                "summary": prompt_text[:200],
                "ts": event.timestamp.isoformat(),
            })
            self._recent_prompts = self._recent_prompts[-20:]

        elif event.event_type == "post_tool":
            file_path = event.payload.get("file", "")
            if file_path and file_path not in self._files_touched:
                self._files_touched.append(file_path)
            tool_name = event.payload.get("tool_name", "")
            self._recent_tools.append({
                "tool": tool_name,
                "file": file_path,
                "turn": self._turn_count,
            })
            self._recent_tools = self._recent_tools[-30:]

        self._save_context(event.session_id)

    def _save_context(self, session_id: str) -> None:
        ctx = {
            "session_id": session_id,
            "turn_count": self._turn_count,
            "files_touched": self._files_touched,
            "recent_prompts": self._recent_prompts[-10:],
            "recent_tools": self._recent_tools[-10:],
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        self._atomic_write(self.state_dir / "session_context.json", ctx)

    def read_context(self) -> dict:
        path = self.state_dir / "session_context.json"
        if not path.exists():
            return {"turn_count": 0, "files_touched": [], "recent_prompts": [], "recent_tools": []}
        return json.loads(path.read_text())

    # --- File Content Cache (LRU, for Arch Sentinel) ---

    @property
    def file_content_cache(self) -> dict[str, str]:
        """Defensive copy of file content cache."""
        return dict(self._file_content_cache)

    def update_file_cache(self, path: str, content: str) -> None:
        """Update cache with LRU eviction. Promotes on re-update."""
        if path in self._file_content_cache:
            self._file_cache_order.remove(path)
        self._file_content_cache[path] = content
        self._file_cache_order.append(path)
        while len(self._file_cache_order) > 20:
            evict = self._file_cache_order.pop(0)
            self._file_content_cache.pop(evict, None)

    # --- Delivery history cache (OT-SEC-006) ---

    def _delivered_ids_cached(self, ttl_seconds: int = 30) -> set:
        """Return set of insight_ids from injection_deliveries, cached with TTL."""
        import time as _time
        now = _time.monotonic()
        if (not hasattr(self, '_delivered_ids_cache') or
                now - getattr(self, '_delivered_ids_cache_time', 0) > ttl_seconds):
            self._delivered_ids_cache = {
                d.get("insight_id")
                for d in self.read_injection_deliveries(n=500)
                if d.get("insight_id")
            }
            self._delivered_ids_cache_time = now
        return self._delivered_ids_cache

    # --- Injections ---

    def queue_injection(self, insight: Insight) -> None:
        """Append an approved insight to the pending injections file.

        Deduplicates by insight_id using structured JSON parsing (not substring
        match). Enforces MAX_QUEUE_PER_MODE to prevent queue flooding.
        Caps injectable_text length to prevent oversized payloads.
        """
        path = self.state_dir / "pending_injections.jsonl"

        # OT-SEC-005: Log oversized injections but preserve full text.
        # Delivery-time truncation in daemon_hooks.py enforces the char limit
        # on additionalContext — no need to destroy content at queue time.
        injectable = insight.injectable_text
        max_text_len = config.MAX_TOKENS_PER_TURN * 4
        if len(injectable) > max_text_len:
            logger.warning(
                "Injection %s exceeds char limit (%d > %d) — will be truncated at delivery",
                insight.insight_id, len(injectable), max_text_len,
            )

        # Parse existing entries for structured dedup and queue depth check
        existing_entries: list[dict] = []
        if path.exists():
            for line in path.read_text().strip().split("\n"):
                if line.strip():
                    try:
                        existing_entries.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue

        # Dedup: structured check by insight_id
        if any(e.get("insight_id") == insight.insight_id for e in existing_entries):
            return "rejected_duplicate_id"

        # Dedup: text-prefix check — catch near-duplicates with different IDs
        text_prefix = insight.injectable_text[:80]
        if any(e.get("injectable_text", "")[:80] == text_prefix for e in existing_entries):
            return "rejected_duplicate_text"

        # Dedup: delivery history — prevent re-queueing already-delivered injections.
        # Closes the deliver→drain→regenerate→requeue cycle (OT-SEC-006).
        if insight.insight_id in self._delivered_ids_cached():
            return "rejected_already_delivered"

        # Production throttle: reject when total queue > 2x delivery capacity per turn
        noise_budget = config.MAX_CURATED_PER_TURN + config.MAX_AUTO_INJECT_PER_TURN
        if len(existing_entries) > noise_budget * 2:
            logger.info(
                "Production throttle: queue=%d > 2x budget=%d — rejecting %s (mode=%s, conf=%.2f)",
                len(existing_entries), noise_budget * 2, insight.insight_id, insight.mode, insight.confidence,
            )
            return "rejected_throttled"

        # ForgeStream subcap: fs-* injections limited to 3 queue slots to prevent
        # meeting bursts from blocking coding-session injections
        if insight.insight_id.startswith("fs-"):
            fs_count = sum(1 for e in existing_entries if e.get("insight_id", "").startswith("fs-"))
            if fs_count >= 3:
                logger.info("ForgeStream subcap: %d fs-* already queued — rejecting %s", fs_count, insight.insight_id)
                return "rejected_fs_subcap"

        # Queue depth enforcement per mode
        mode_count = sum(1 for e in existing_entries if e.get("mode") == insight.mode)
        if mode_count >= config.MAX_QUEUE_PER_MODE:
            logger.warning(
                "Queue full for mode %s (%d >= %d) — rejecting %s",
                insight.mode, mode_count, config.MAX_QUEUE_PER_MODE, insight.insight_id,
            )
            return "rejected_queue_full"

        # Circular loop detection: trace ancestry, reject if cycle found
        if insight.parent_id:
            visited = {insight.insight_id}
            current_parent = insight.parent_id
            for _ in range(20):  # max depth
                if current_parent in visited:
                    return "rejected_circular_loop"
                found = False
                for entry in existing_entries:
                    if entry.get("insight_id") == current_parent:
                        visited.add(current_parent)
                        current_parent = entry.get("parent_id", "")
                        found = True
                        break
                if not found or not current_parent:
                    break

        # Resolve origin_mode from parent_id — if this injection was
        # derived from another mode's injection, carry the original mode
        origin_mode = ""
        if insight.parent_id:
            for existing in existing_entries:
                if existing.get("insight_id") == insight.parent_id:
                    origin_mode = existing.get("mode", "")
                    break
            # Also check stale pileup (parent may have aged out)
            if not origin_mode:
                for stale in self.read_stale_pileup():
                    if stale.get("insight_id") == insight.parent_id:
                        origin_mode = stale.get("mode", "")
                        break

        entry = {
            "insight_id": insight.insight_id,
            "mode": insight.mode,
            "injectable_text": injectable,
            "confidence": insight.confidence,
            "queued_at": datetime.now(timezone.utc).isoformat(),
            "parent_id": insight.parent_id or "",
            "origin_mode": origin_mode,
        }
        with path.open("a") as f:
            f.write(json.dumps(entry) + "\n")
        return "queued"

    def rotate_stale_injections(self) -> int:
        """Rotate expired injections from pending to stale_pileup.jsonl.

        Returns count of rotated entries.
        """
        import config as _config
        pending_path = self.state_dir / "pending_injections.jsonl"
        if not pending_path.exists():
            return 0
        lines = pending_path.read_text().strip().split("\n")
        if not lines or not lines[0].strip():
            return 0

        now = datetime.now(timezone.utc)
        default_ttl = _config.INJECTION_TTL_HOURS * 3600
        fresh: list[str] = []
        stale: list[dict] = []

        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
                queued_at = entry.get("queued_at", "")
                if queued_at:
                    ts = datetime.fromisoformat(queued_at.replace("Z", "+00:00"))
                    age_seconds = (now - ts).total_seconds()
                    # Per-mode TTL: generative modes get longer delivery windows
                    entry_mode = entry.get("mode", "")
                    ttl_seconds = _config.INJECTION_TTL_PER_MODE.get(entry_mode, _config.INJECTION_TTL_HOURS) * 3600
                    if age_seconds > ttl_seconds:
                        entry["expired_at"] = now.isoformat()
                        entry["age_hours"] = round(age_seconds / 3600, 1)
                        stale.append(entry)
                        continue
                fresh.append(line)
            except (json.JSONDecodeError, ValueError):
                fresh.append(line)

        if stale:
            pileup_path = self.state_dir / "stale_pileup.jsonl"
            with pileup_path.open("a") as f:
                for entry in stale:
                    f.write(json.dumps(entry) + "\n")
            content = "\n".join(fresh) + ("\n" if fresh else "")
            self._atomic_write_str(pending_path, content)

        return len(stale)

    def reconcile_implemented_injections(self) -> int:
        """Remove pending injections whose target files have been Edit/Written.

        Scans injectable_text for file references, cross-references with
        files that received Edit/Write this session. Injections where ALL
        referenced files were modified are moved to stale_pileup.
        """
        import re as _re

        pending_path = self.state_dir / "pending_injections.jsonl"
        if not pending_path.exists():
            return 0

        lines = pending_path.read_text().strip().split("\n")
        if not lines or not lines[0].strip():
            return 0

        edited_basenames: set[str] = set()
        for t in self._recent_tools:
            if t.get("tool") in ("Edit", "Write") and t.get("file"):
                path = t["file"]
                edited_basenames.add(path.rsplit("/", 1)[-1] if "/" in path else path)

        if not edited_basenames:
            return 0

        file_ref_re = _re.compile(r'([\w-]+\.(?:py|rs|sh|ts|js|toml|json|md))(?::\d+)?')

        fresh: list[str] = []
        reconciled: list[dict] = []
        now = datetime.now(timezone.utc)

        for line in lines:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                fresh.append(line)
                continue

            text = entry.get("injectable_text", "")
            file_refs = set(file_ref_re.findall(text))

            if not file_refs:
                fresh.append(line)
                continue

            if all(ref in edited_basenames for ref in file_refs):
                entry["expired_at"] = now.isoformat()
                entry["reason"] = "implemented"
                entry["matched_files"] = sorted(file_refs)
                reconciled.append(entry)
            else:
                fresh.append(line)

        if reconciled:
            pileup_path = self.state_dir / "stale_pileup.jsonl"
            with pileup_path.open("a") as f:
                for entry in reconciled:
                    f.write(json.dumps(entry) + "\n")
            content = "\n".join(fresh) + ("\n" if fresh else "")
            self._atomic_write_str(pending_path, content)

        return len(reconciled)

    def read_stale_pileup(self) -> list[dict]:
        """Read the stale pileup — expired injections preserved as institutional memory."""
        path = self.state_dir / "stale_pileup.jsonl"
        if not path.exists():
            return []
        entries = []
        for line in path.read_text().strip().split("\n"):
            if line.strip():
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return entries

    def read_injection_deliveries(self, n: int = 100, mode: str = "") -> list[dict]:
        """Read the injection delivery audit trail."""
        path = self.state_dir / "injection_deliveries.jsonl"
        if not path.exists():
            return []
        entries = []
        for line in path.read_text().strip().split("\n"):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                if mode and entry.get("mode") != mode:
                    continue
                entries.append(entry)
            except json.JSONDecodeError:
                continue
        return entries[-n:]

    def read_pending_injections(self) -> list[dict]:
        # Auto-rotate stale injections before reading
        self.rotate_stale_injections()
        path = self.state_dir / "pending_injections.jsonl"
        if not path.exists():
            return []
        lines = path.read_text().strip().split("\n")
        return [json.loads(line) for line in lines if line.strip()]

    def rewrite_pending_injections(self, entries: list[dict]) -> None:
        """Atomically replace pending_injections.jsonl with only the given entries.

        Used after noise budget selection to preserve undelivered curated
        injections for the next turn, while removing delivered ones.
        """
        path = self.state_dir / "pending_injections.jsonl"
        if entries:
            content = "\n".join(json.dumps(e) for e in entries) + "\n"
            self._atomic_write_str(path, content)
        elif path.exists():
            self._atomic_write_str(path, "")

    def clear_pending_injections(self) -> None:
        path = self.state_dir / "pending_injections.jsonl"
        if path.exists():
            path.write_text("")
            # Verify the clear actually worked — belt-and-suspenders
            if path.exists() and path.stat().st_size > 0:
                with open(path, "w") as f:
                    f.truncate(0)

    def queue_depth(self, mode: str) -> int:
        """Count events in a mode's event queue.

        Uses an in-memory cache after first call. The cache is incremented
        on route_event writes so subsequent calls are O(1).
        Falls back to a fast byte-level newline count on cache miss.
        """
        cached = self._queue_depth_cache.get(mode)
        if cached is not None:
            return cached
        count = self._count_lines_fast(mode)
        self._queue_depth_cache[mode] = count
        return count

    def _count_lines_fast(self, mode: str) -> int:
        """Count newlines in a mode's events file without loading it into memory."""
        events_file = self.state_dir / "modes" / mode / "events.jsonl"
        if not events_file.exists():
            return 0
        try:
            count = 0
            with events_file.open("rb") as f:
                while chunk := f.read(65536):
                    count += chunk.count(b"\n")
            return count
        except Exception:
            return 0

    # --- Event Consumption Cursors ---

    def read_events_since(self, mode: str, after_event_id: str = "") -> list[dict]:
        """Read events from a mode's queue after a given event_id.

        Streams the file line-by-line instead of loading it entirely into memory.
        """
        events_file = self.state_dir / "modes" / mode / "events.jsonl"
        if not events_file.exists():
            return []
        events = []
        found_cursor = not bool(after_event_id)  # if no cursor, return all
        try:
            with events_file.open("r") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                        if found_cursor:
                            events.append(event)
                        elif event.get("event_id") == after_event_id:
                            found_cursor = True
                    except json.JSONDecodeError:
                        continue
        except Exception:
            pass
        return events

    def save_cursor(self, mode: str, event_id: str) -> None:
        """Save the last consumed event_id for a mode."""
        path = self.state_dir / "modes" / mode / "cursor.json"
        self._atomic_write(path, {
            "last_event_id": event_id,
            "ts": datetime.now(timezone.utc).isoformat(),
        })

    def load_cursor(self, mode: str) -> str:
        """Load the last consumed event_id for a mode."""
        path = self.state_dir / "modes" / mode / "cursor.json"
        if not path.exists():
            return ""
        try:
            return json.loads(path.read_text()).get("last_event_id", "")
        except (json.JSONDecodeError, KeyError):
            return ""

    # --- Context Library (SOS-2 Context-Space) ---

    def append_context_library(self, mode: str, entry: "ContextEntry") -> None:
        """Append a validated entry to a mode's context library with content-hash dedup."""
        from models import ContextEntry
        if not isinstance(entry, ContextEntry):
            raise TypeError("entry must be a ContextEntry")

        # Content hash dedup: number-and-hash-invariant first-40-words fingerprint.
        # Strips digits, hex hashes, and truncated tails so near-identical
        # entries (e.g. "N files changed..." with varying file lists) collide. (OT-SEC-006)
        import re as _re_dedup

        def _fingerprint(text: str) -> frozenset:
            t = _re_dedup.sub(r'\d+', 'N', text.lower())
            t = _re_dedup.sub(r'[a-f0-9]{6,}', 'H', t)
            t = _re_dedup.sub(r'\.\.\.[^\s]*', '...', t)
            return frozenset(t.split()[:40])

        new_sig = _fingerprint(entry.content)
        existing = self.read_context_library(mode)
        existing_sigs = {_fingerprint(e.content) for e in existing}
        if new_sig in existing_sigs:
            return  # Duplicate content — skip

        # Max-entries cap: evict lowest-confidence entry when at capacity.
        # Retry on TOCTOU race (concurrent writer may have archived same entry). (OT-SEC-006)
        MAX_CONTEXT_ENTRIES_PER_MODE = 50
        if len(existing) >= MAX_CONTEXT_ENTRIES_PER_MODE:
            sorted_by_conf = sorted(existing, key=lambda e: e.confidence)
            archived = self.archive_context_entry(mode, sorted_by_conf[0].entry_id)
            if not archived:
                # Concurrent writer already archived it — re-read and retry once
                existing = self.read_context_library(mode)
                if len(existing) >= MAX_CONTEXT_ENTRIES_PER_MODE:
                    sorted_by_conf = sorted(existing, key=lambda e: e.confidence)
                    if not self.archive_context_entry(mode, sorted_by_conf[0].entry_id):
                        return  # Still failing — skip append to prevent unbounded growth

        path = self.state_dir / "modes" / mode / "context_library.jsonl"
        with path.open("a") as f:
            f.write(entry.model_dump_json() + "\n")
        payload = entry.model_dump(mode="json")
        self._shared_events().write_event(
            "context_library_events",
            "context_library.append",
            payload,
            session_id=entry.source_session,
            mode=mode,
            content_hash=entry.entry_id,
            extra={"content": entry.content},
        )
        if entry.entry_type == "learning":
            self._shared_events().write_event(
                "learning_events",
                "learning.append",
                payload,
                session_id=entry.source_session,
                mode=mode,
                content_hash=entry.entry_id,
            )

    def read_context_library(self, mode: str) -> list:
        """Read all entries from a mode's context library."""
        from models import ContextEntry
        path = self.state_dir / "modes" / mode / "context_library.jsonl"
        if not path.exists():
            return []
        entries = []
        for line in path.read_text().strip().split("\n"):
            if line.strip():
                try:
                    entries.append(ContextEntry.model_validate_json(line))
                except Exception:
                    continue
        return [e for e in entries if e.archived_at is None]

    def archive_context_entry(self, mode: str, entry_id: str) -> bool:
        """Move an entry to context_library_archive.jsonl with archived_at timestamp."""
        from models import ContextEntry
        lib_path = self.state_dir / "modes" / mode / "context_library.jsonl"
        archive_path = self.state_dir / "modes" / mode / "context_library_archive.jsonl"
        if not lib_path.exists():
            return False

        lines = lib_path.read_text().strip().split("\n")
        new_lines = []
        archived = False
        for line in lines:
            if not line.strip():
                continue
            try:
                entry = ContextEntry.model_validate_json(line)
                if entry.entry_id == entry_id:
                    entry.archived_at = datetime.now(timezone.utc)
                    with archive_path.open("a") as f:
                        f.write(entry.model_dump_json() + "\n")
                    self._shared_events().write_event(
                        "context_library_events",
                        "context_library.archive",
                        entry.model_dump(mode="json"),
                        session_id=entry.source_session,
                        mode=mode,
                        content_hash=f"{entry.entry_id}:archive",
                        extra={"content": entry.content},
                    )
                    archived = True
                else:
                    new_lines.append(line)
            except Exception:
                new_lines.append(line)

        if archived:
            lib_path.write_text("\n".join(new_lines) + "\n" if new_lines else "")
        return archived

    # --- SOS State ---

    def save_sos(self, state: SOSState) -> None:
        path = self.state_dir / "modes" / state.mode / "sos_state.json"
        self._atomic_write_str(path, state.model_dump_json(indent=2))

    def load_sos(self, mode: str) -> SOSState:
        path = self.state_dir / "modes" / mode / "sos_state.json"
        if path.exists():
            return SOSState.model_validate_json(path.read_text())
        defaults = config.MODE_DEFAULTS.get(mode, {})
        return SOSState(
            mode=mode,
            weights=dict(defaults),
            initial_weights=dict(defaults),
        )

    # --- Event Log Reading (Layer 2 Hydration) ---

    def read_recent_events(self, n: int = 20, event_types: list[str] | None = None) -> list[dict]:
        """Read the last N entries from the project's event_log.jsonl.

        Optionally filter by event type (user_prompt, assistant_response, etc.)
        """
        path = self.state_dir / "event_log.jsonl"
        if not path.exists():
            return []
        try:
            lines = path.read_text().strip().split("\n")
            entries = []
            for line in reversed(lines):
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                    if event_types is None or entry.get("type") in event_types:
                        entries.append(entry)
                        if len(entries) >= n:
                            break
                except json.JSONDecodeError:
                    continue
            entries.reverse()  # chronological order
            return entries
        except Exception:
            return []

    # --- GRPO Orbit Tracking ---

    def record_orbit(self, mode: str, evaluator_value: float, weights: dict) -> None:
        path = self.state_dir / "grpo" / "trajectories.jsonl"
        entry = {
            "mode": mode,
            "evaluator": evaluator_value,
            "weights": weights,
            "ts": datetime.now(timezone.utc).isoformat(),
        }
        with path.open("a") as f:
            f.write(json.dumps(entry) + "\n")
        self._shared_events().write_event(
            "grpo_events",
            "grpo.orbit",
            entry,
            mode=mode,
            extra={"reward": evaluator_value, "scope": "mode"},
        )

    # --- Session Breadth Tracking ---

    def append_session_breadth(self, mode: str, entry: dict) -> None:
        """Append session adoption data for breadth computation."""
        path = self.state_dir / "modes" / mode / "session_breadth.jsonl"
        with path.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    def read_session_breadth(self, mode: str, window: int = 10) -> list[dict]:
        """Read last N session breadth entries (reverse scan for efficiency)."""
        path = self.state_dir / "modes" / mode / "session_breadth.jsonl"
        if not path.exists():
            return []
        lines = path.read_text().strip().split("\n")
        entries = []
        for line in reversed(lines):
            if line.strip():
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            if len(entries) >= window:
                break
        return list(reversed(entries))

    # --- Scoring History ---

    def append_scoring_history(self, entry: dict) -> None:
        """Append a scoring result to scoring_history.jsonl."""
        path = self.state_dir / "scoring_history.jsonl"
        with path.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    def read_scoring_history(self, n: int = 100) -> list[dict]:
        """Read last N scoring history entries."""
        path = self.state_dir / "scoring_history.jsonl"
        if not path.exists():
            return []
        lines = path.read_text().strip().split("\n")
        entries = []
        for line in reversed(lines):
            if line.strip():
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            if len(entries) >= n:
                break
        return list(reversed(entries))

    # --- Helpers ---

    def _atomic_write(self, path: Path, data: dict) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, default=str))
        tmp.rename(path)

    def _atomic_write_str(self, path: Path, content: str) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(content)
        tmp.rename(path)
