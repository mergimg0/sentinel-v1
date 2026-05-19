"""Compaction Bridge -- detects conversation compaction and reinjects critical facts.

When CC compacts the conversation (at ~100K input tokens), verified facts are
lost from the model's context. The bridge detects this via message count drop
and reinjects top-value cached facts on the next tool call.

Integration:
    - PostToolUse hook tracks message count via check_compaction()
    - PreToolUse hook calls generate_reinject_context() after compaction detected
    - Bridges to VerificationCache for cached fact retrieval

Section 8.2 of SPEC_SENTINEL_V3_ARCHITECTURE.md
"""

from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger("sentinel.compaction_bridge")


class CompactionBridge:
    """Detects conversation compaction and reinjects critical cached facts."""

    def __init__(self):
        self._last_message_count: dict[str, int] = {}  # session_id -> last count
        self._compaction_pending: dict[str, bool] = {}  # session_id -> needs reinject

    def check_compaction(self, session_id: str, current_message_count: int) -> bool:
        """Returns True if compaction detected (message count decreased)."""
        last = self._last_message_count.get(session_id, 0)
        self._last_message_count[session_id] = current_message_count
        if current_message_count < last and last > 0:
            self._compaction_pending[session_id] = True
            logger.info("Compaction detected for session %s: %d -> %d",
                        session_id, last, current_message_count)
            return True
        return False

    def has_pending_reinject(self, session_id: str) -> bool:
        return self._compaction_pending.get(session_id, False)

    def clear_pending(self, session_id: str) -> None:
        self._compaction_pending.pop(session_id, None)

    def generate_reinject_context(self, cache_data: dict, max_facts: int = 5) -> Optional[str]:
        """Generate additionalContext with top cached facts.

        Args:
            cache_data: The VerificationCache._data dict with reads/searches/globs sections.
            max_facts: Maximum facts to reinject.

        Ranking: by recency (turn number), then by frequency.
        Max chars: 600 (higher than normal 400 because compaction is high-value).
        """
        facts = []

        # Collect read entries sorted by recency
        reads = cache_data.get("reads", {})
        sorted_reads = sorted(reads.items(), key=lambda x: x[1].get("turn", 0), reverse=True)

        for file_path, entry in sorted_reads[:max_facts]:
            key_facts = extract_key_facts(file_path, entry.get("summary", ""))
            facts_str = ", ".join(key_facts) if key_facts else entry.get("summary", "")[:80]
            facts.append(f"- {file_path}: {facts_str} (turn {entry.get('turn', '?')})")

        if not facts:
            return None

        text = "Session compacted. Key verified facts preserved:\n" + "\n".join(facts)
        return text[:600]


def extract_key_facts(file_path: str, content: str) -> list[str]:
    """Extract key facts from file content for cache summary.

    Enhancement over the existing first-200-chars approach:
    - Function/class names (from def/class keywords)
    - Import statements
    - Configuration values
    - Line count
    """
    facts = []
    lines = content.split("\n") if content else []
    if lines:
        facts.append(f"{len(lines)} lines")

    for line in lines[:100]:
        stripped = line.strip()
        if stripped.startswith("def ") or stripped.startswith("class "):
            name = stripped.split("(")[0].split(":")[0].replace("def ", "").replace("class ", "")
            if name:
                facts.append(name)
            if len(facts) >= 5:
                break
        elif stripped.startswith("import ") or stripped.startswith("from "):
            module = stripped.split()[1] if len(stripped.split()) > 1 else ""
            if module and len(facts) < 5:
                facts.append(f"imports {module}")
    return facts[:5]


# --- Module-level singleton ---

_bridge: Optional[CompactionBridge] = None


def get_bridge() -> CompactionBridge:
    global _bridge
    if _bridge is None:
        _bridge = CompactionBridge()
    return _bridge


def on_post_tool_compaction_check(session_id: str, message_count: int) -> bool:
    """Called from hook_post_tool to check for compaction."""
    return get_bridge().check_compaction(session_id, message_count)


def on_pre_tool_compaction_reinject(session_id: str, cache_data: dict) -> Optional[str]:
    """Called from hook_pre_tool to reinject facts after compaction."""
    bridge = get_bridge()
    if not bridge.has_pending_reinject(session_id):
        return None
    bridge.clear_pending(session_id)
    return bridge.generate_reinject_context(cache_data)
