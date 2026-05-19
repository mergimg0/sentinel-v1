"""Verification Oracle -- prevents the 17% verification spiral.

Caches tool results per session. When an agent attempts to re-read a file
or re-search a pattern it already verified, injects the cached result as
additionalContext instead of allowing the redundant operation.

Integration:
    - PostToolUse feeds cache via record_tool_result()
    - PreToolUse checks cache via check_cache()
    - Cache is per-project, per-session, stored in session state dir

SOS framing:
    - This is a Constraint Preservation operation (Axiom 3).
      Adding the oracle does not change the evaluator E or the update delta.
      It preserves prior verified facts as a constraint predicate C.
    - Bounded Step (Axiom 2): The injection is pure context addition.
      No tool input mutation, no permission override.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Optional

import config

logger = logging.getLogger("sentinel.verification_oracle")


class VerificationCache:
    """Per-session cache of verified tool results.

    Storage format (JSON file in session state dir):
    {
        "reads": {
            "<file_path>": {
                "turn": int,
                "lines_read": int,
                "offset": int,
                "limit": int,
                "content_hash": str,  # SHA-256 of first 500 chars
                "summary": str,       # First 200 chars of content
                "last_injected_turn": int,
            },
            ...
        },
        "searches": {
            "<pattern>|<path>": {
                "turn": int,
                "file_count": int,
                "files": [str, ...],  # Up to 10 file paths
                "last_injected_turn": int,
            },
            ...
        },
        "globs": {
            "<pattern>": {
                "turn": int,
                "file_count": int,
                "files": [str, ...],  # Up to 10 file paths
                "last_injected_turn": int,
            },
            ...
        }
    }
    """

    def __init__(self, cache_path: Path):
        self._path = cache_path
        self._data: dict = {"reads": {}, "searches": {}, "globs": {}}
        self._load()

    def _load(self) -> None:
        if self._path.exists():
            try:
                self._data = json.loads(self._path.read_text())
            except (json.JSONDecodeError, OSError):
                self._data = {"reads": {}, "searches": {}, "globs": {}}

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=None, separators=(",", ":")))
        tmp.rename(self._path)

    def _evict_if_full(self, section: str) -> None:
        """Evict oldest entries if section exceeds max entries."""
        max_entries = getattr(config, "VERIFICATION_MAX_ENTRIES", 200)
        entries = self._data.get(section, {})
        if len(entries) > max_entries:
            sorted_keys = sorted(entries, key=lambda k: entries[k].get("turn", 0))
            for k in sorted_keys[: len(entries) - max_entries]:
                del entries[k]

    # --- Recording (called from hook_post_tool) ---

    def record_read(self, file_path: str, turn: int,
                    offset: int, limit: int, content_preview: str) -> None:
        """Record a Read tool result."""
        content_hash = hashlib.sha256(content_preview[:500].encode()).hexdigest()[:16]
        lines_estimate = content_preview.count("\n") + 1 if content_preview else 0
        self._data["reads"][file_path] = {
            "turn": turn,
            "lines_read": lines_estimate,
            "offset": offset,
            "limit": limit,
            "content_hash": content_hash,
            "summary": content_preview[:200].replace("\n", " "),
            "last_injected_turn": 0,
        }
        self._evict_if_full("reads")
        self._save()

    def record_grep(self, pattern: str, search_path: str,
                    turn: int, file_count: int, files: list[str]) -> None:
        """Record a Grep tool result."""
        cache_key = f"{pattern}|{search_path}"
        self._data["searches"][cache_key] = {
            "turn": turn,
            "file_count": file_count,
            "files": files[:10],
            "last_injected_turn": 0,
        }
        self._evict_if_full("searches")
        self._save()

    def record_glob(self, pattern: str, turn: int,
                    file_count: int, files: list[str]) -> None:
        """Record a Glob tool result."""
        self._data["globs"][pattern] = {
            "turn": turn,
            "file_count": file_count,
            "files": files[:10],
            "last_injected_turn": 0,
        }
        self._evict_if_full("globs")
        self._save()

    # --- Checking (called from hook_pre_tool) ---

    def check_read(self, file_path: str, current_turn: int) -> Optional[str]:
        """Check if a Read was already cached. Returns additionalContext or None."""
        entry = self._data["reads"].get(file_path)
        if not entry:
            return None

        ttl = getattr(config, "VERIFICATION_CACHE_TTL_TURNS", 8)
        age = current_turn - entry["turn"]
        if age > ttl or age <= 0:
            return None

        min_gap = getattr(config, "VERIFICATION_MIN_REINJECT_GAP", 2)
        if current_turn - entry.get("last_injected_turn", 0) < min_gap:
            return None

        entry["last_injected_turn"] = current_turn
        self._save()

        max_chars = getattr(config, "VERIFICATION_MAX_CONTEXT_CHARS", 400)
        msg = (
            f"[ORACLE] You already read {file_path} at turn {entry['turn']} "
            f"({age} turns ago, {entry['lines_read']} lines, "
            f"offset={entry['offset']}, limit={entry['limit']}). "
            f"Hash: {entry['content_hash']}."
        )
        return msg[:max_chars]

    def check_grep(self, pattern: str, search_path: str,
                   current_turn: int) -> Optional[str]:
        """Check if a Grep was already cached. Returns additionalContext or None."""
        cache_key = f"{pattern}|{search_path}"
        entry = self._data["searches"].get(cache_key)
        if not entry:
            return None

        ttl = getattr(config, "VERIFICATION_CACHE_TTL_TURNS", 8)
        age = current_turn - entry["turn"]
        if age > ttl or age <= 0:
            return None

        min_gap = getattr(config, "VERIFICATION_MIN_REINJECT_GAP", 2)
        if current_turn - entry.get("last_injected_turn", 0) < min_gap:
            return None

        entry["last_injected_turn"] = current_turn
        self._save()

        max_chars = getattr(config, "VERIFICATION_MAX_CONTEXT_CHARS", 400)
        files_preview = ", ".join(entry["files"][:5])
        more = f" (+{entry['file_count'] - 5} more)" if entry["file_count"] > 5 else ""
        msg = (
            f"[ORACLE] You already searched '{pattern}' at turn {entry['turn']} "
            f"({age} turns ago). Found {entry['file_count']} files: {files_preview}{more}."
        )
        return msg[:max_chars]

    def check_glob(self, pattern: str, current_turn: int) -> Optional[str]:
        """Check if a Glob was already cached. Returns additionalContext or None."""
        entry = self._data["globs"].get(pattern)
        if not entry:
            return None

        ttl = getattr(config, "VERIFICATION_CACHE_TTL_TURNS", 8)
        age = current_turn - entry["turn"]
        if age > ttl or age <= 0:
            return None

        min_gap = getattr(config, "VERIFICATION_MIN_REINJECT_GAP", 2)
        if current_turn - entry.get("last_injected_turn", 0) < min_gap:
            return None

        entry["last_injected_turn"] = current_turn
        self._save()

        max_chars = getattr(config, "VERIFICATION_MAX_CONTEXT_CHARS", 400)
        files_preview = ", ".join(entry["files"][:5])
        more = f" (+{entry['file_count'] - 5} more)" if entry["file_count"] > 5 else ""
        msg = (
            f"[ORACLE] You already globbed '{pattern}' at turn {entry['turn']} "
            f"({age} turns ago). Found {entry['file_count']} files: {files_preview}{more}."
        )
        return msg[:max_chars]

    # --- Invalidation ---

    def invalidate_file(self, file_path: str) -> None:
        """Invalidate cache for a file that was just edited/written."""
        self._data["reads"].pop(file_path, None)
        for key, entry in list(self._data["searches"].items()):
            if file_path in entry.get("files", []):
                del self._data["searches"][key]
        for key, entry in list(self._data["globs"].items()):
            if file_path in entry.get("files", []):
                del self._data["globs"][key]
        self._save()

    def stats(self) -> dict:
        """Return cache statistics."""
        return {
            "reads_cached": len(self._data.get("reads", {})),
            "searches_cached": len(self._data.get("searches", {})),
            "globs_cached": len(self._data.get("globs", {})),
        }


# --- Module-level API for daemon_hooks integration ---

_caches: dict[str, VerificationCache] = {}


def get_cache(state_dir: Path, session_id: str) -> VerificationCache:
    """Get or create a VerificationCache for a session."""
    cache_key = f"{state_dir}:{session_id}"
    if cache_key not in _caches:
        cache_path = state_dir / "verification_cache" / f"{session_id}.json"
        _caches[cache_key] = VerificationCache(cache_path)
    return _caches[cache_key]


def on_post_tool(state_dir: Path, session_id: str, turn: int,
                 tool_name: str, tool_input: dict, tool_output_summary: str) -> None:
    """Called from hook_post_tool to record tool results."""
    cache = get_cache(state_dir, session_id)

    if tool_name == "Read":
        file_path = tool_input.get("file_path", "")
        if file_path:
            cache.record_read(
                file_path=file_path,
                turn=turn,
                offset=tool_input.get("offset", 0),
                limit=tool_input.get("limit", 0),
                content_preview=tool_output_summary,
            )

    elif tool_name == "Grep":
        pattern = tool_input.get("pattern", "")
        search_path = tool_input.get("path", ".")
        if pattern:
            cache.record_grep(
                pattern=pattern,
                search_path=search_path,
                turn=turn,
                file_count=0,
                files=[],
            )

    elif tool_name == "Glob":
        pattern = tool_input.get("pattern", "")
        if pattern:
            cache.record_glob(
                pattern=pattern,
                turn=turn,
                file_count=0,
                files=[],
            )

    elif tool_name in ("Edit", "Write"):
        file_path = tool_input.get("file_path", "")
        if file_path:
            cache.invalidate_file(file_path)


def on_pre_tool(state_dir: Path, session_id: str, turn: int,
                tool_name: str, tool_input: dict) -> Optional[str]:
    """Called from hook_pre_tool. Returns additionalContext or None."""
    cache = get_cache(state_dir, session_id)

    if tool_name == "Read":
        file_path = tool_input.get("file_path", "")
        if file_path:
            return cache.check_read(file_path, turn)

    elif tool_name == "Grep":
        pattern = tool_input.get("pattern", "")
        search_path = tool_input.get("path", ".")
        if pattern:
            return cache.check_grep(pattern, search_path, turn)

    elif tool_name == "Glob":
        pattern = tool_input.get("pattern", "")
        if pattern:
            return cache.check_glob(pattern, turn)

    return None
