"""Session Compaction -- managed context summarization for mode terminals.

Models CC's compact.rs pattern: when context exceeds a threshold,
preserve the N most recent items verbatim and summarize the rest.

Applied to:
  - Mode event queues (events.jsonl grows unbounded)
  - Session context (recent_prompts, recent_tools accumulate)
  - Injection history (pending + delivered can grow large)

Compaction triggers:
  - Event queue exceeds COMPACT_THRESHOLD_EVENTS
  - Session context exceeds COMPACT_THRESHOLD_KB

After compaction:
  - Recent N items preserved verbatim
  - Older items summarized into a single "compaction summary" block
  - Summary captures: event types seen, tools used, files touched, key findings
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import config

logger = logging.getLogger("sentinel.compaction")

# Thresholds
COMPACT_THRESHOLD_EVENTS = 1000
COMPACT_PRESERVE_RECENT = 50
COMPACT_THRESHOLD_KB = 500
COMPACT_CONTEXT_PRESERVE = 20


@dataclass
class CompactionResult:
    """Result of a compaction operation."""
    compacted: bool = False
    removed_count: int = 0
    preserved_count: int = 0
    summary_text: str = ""
    estimated_saved_kb: float = 0.0


def compact_event_queue(events_path: Path, mode: str) -> CompactionResult:
    """Compact a mode's event queue, preserving recent events."""
    if not events_path.exists():
        return CompactionResult()

    lines = events_path.read_text().strip().split("\n")
    total = len(lines)

    if total <= COMPACT_THRESHOLD_EVENTS:
        return CompactionResult()

    events = []
    for line in lines:
        if line.strip():
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    if len(events) <= COMPACT_THRESHOLD_EVENTS:
        return CompactionResult()

    cut = len(events) - COMPACT_PRESERVE_RECENT
    old_events = events[:cut]
    recent_events = events[cut:]

    summary = _summarize_events(old_events, mode)

    compaction_entry = {
        "event_type": "compaction_summary",
        "session_id": "sentinel-compaction",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "payload": {
            "mode": mode,
            "summarized_count": len(old_events),
            "summary": summary,
            "compacted_at": datetime.now(timezone.utc).isoformat(),
        },
    }

    # Atomic rewrite
    tmp = events_path.with_suffix(".compact.tmp")
    with tmp.open("w") as f:
        f.write(json.dumps(compaction_entry) + "\n")
        for event in recent_events:
            f.write(json.dumps(event) + "\n")
    tmp.rename(events_path)

    original_size = sum(len(line) for line in lines) / 1024
    new_size = events_path.stat().st_size / 1024

    result = CompactionResult(
        compacted=True,
        removed_count=len(old_events),
        preserved_count=len(recent_events),
        summary_text=summary,
        estimated_saved_kb=original_size - new_size,
    )

    logger.info("Compacted %s: %d -> %d events (saved %.1fKB)",
                mode, total, len(recent_events) + 1, result.estimated_saved_kb)

    return result


def _summarize_events(events: list[dict], mode: str) -> str:
    """Summarize a batch of events into a compact text block."""
    if not events:
        return "No events to summarize."

    timestamps = [e.get("timestamp", "") for e in events if e.get("timestamp")]
    time_range = f"{timestamps[0][:19]} to {timestamps[-1][:19]}" if timestamps else "unknown"

    type_counts: dict[str, int] = {}
    for e in events:
        et = e.get("event_type", "unknown")
        type_counts[et] = type_counts.get(et, 0) + 1

    files: set[str] = set()
    for e in events:
        f = e.get("payload", {}).get("file", "")
        if f:
            files.add(f)

    tools: set[str] = set()
    for e in events:
        t = e.get("payload", {}).get("tool_name", "")
        if t:
            tools.add(t)

    sessions: set[str] = set()
    for e in events:
        s = e.get("session_id", "")
        if s:
            sessions.add(s)

    top_types = sorted(type_counts.items(), key=lambda x: -x[1])[:5]
    summary = (
        f"[COMPACTION] {mode}: {len(events)} events from {time_range}. "
        f"Types: {', '.join(f'{t}:{c}' for t, c in top_types)}. "
        f"Files: {len(files)} touched. "
        f"Tools: {', '.join(sorted(tools)[:10])}. "
        f"Sessions: {len(sessions)}."
    )

    return summary


def compact_mode_queues(state_dir: Path) -> dict[str, CompactionResult]:
    """Run compaction across all mode queues. Called during sleep cycles."""
    results = {}
    for mode in config.ALL_MODES:
        events_path = state_dir / "modes" / mode / "events.jsonl"
        results[mode] = compact_event_queue(events_path, mode)
    return results
