"""Arch Sentinel daemon-side heuristics.

Detect architectural issues in edited files: large modules, circular imports.
Uses an LRU file content cache populated from Edit/Write events — no direct
filesystem access. Advisory-level confidence (0.65-0.70).
"""

from __future__ import annotations

import re
from typing import Optional, NamedTuple


class ArchResult(NamedTuple):
    pattern: str
    confidence: float
    injectable_text: str


_GENERATED_PATTERNS = re.compile(
    r"node_modules/|dist/|\.min\.|__pycache__/|\.pyc$|vendor/|build/"
)

_IMPORT_RE = re.compile(
    r"^\s*(?:import\s+[\w.]+|from\s+\.{0,3}([\w.]+)\s+import)", re.MULTILINE
)


def detect_large_module(file_path: str, line_count: int) -> Optional[ArchResult]:
    """Flag files >500 lines, skip generated/vendored paths."""
    if _GENERATED_PATTERNS.search(file_path):
        return None
    if line_count > 500:
        return ArchResult(
            "large_module",
            0.65,
            f"[SENTINEL:ARCH_SENTINEL] {file_path} is {line_count} lines "
            f"— consider splitting into submodules",
        )
    return None


def detect_circular_import(
    edited_file: str,
    edited_content: str,
    recent_file_cache: dict[str, str],
) -> Optional[ArchResult]:
    """Bidirectional import check using event-cache, no filesystem access.

    recent_file_cache: {file_path: content} from recent Edit/Write events.
    Only checks files already in the cache — returns None if the imported
    module hasn't been touched this session (by design).
    """
    from pathlib import Path

    imports_in_edited = set()
    for m in _IMPORT_RE.finditer(edited_content):
        mod = m.group(1) or m.group(0).split()[-1]
        imports_in_edited.add(mod.split(".")[0])

    edited_module = Path(edited_file).stem

    for imported_mod in imports_in_edited:
        for cached_path, cached_content in recent_file_cache.items():
            cached_stem = Path(cached_path).stem
            if cached_stem != imported_mod:
                continue
            if re.search(
                rf"\bimport\b.*\b{re.escape(edited_module)}\b",
                cached_content,
            ):
                return ArchResult(
                    "circular_import",
                    0.70,
                    f"[SENTINEL:ARCH_SENTINEL] Potential circular import: "
                    f"{edited_file} <-> {cached_path}",
                )
    return None
