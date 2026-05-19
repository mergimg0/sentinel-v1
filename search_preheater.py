"""Search Preheater -- pre-computed codebase index for O(1) search hints.

Generates a file listing at session start. When agents search for files
or patterns, the preheater checks the index and injects hints about
likely locations before the search executes.

Integration:
    - hook_pre_tool calls on_pre_tool() for Glob/Grep/Read
    - Index is generated lazily on first call per session
    - Index is refreshed if older than INDEX_TTL_SECONDS

SOS framing:
    - Variance Acceleration (Theorem 9.1): The preheater reduces search
      variance by providing a prior. Agents still search, but start from
      a better initial distribution. This accelerates convergence by
      reducing the expected number of search iterations.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import subprocess
import time
from pathlib import Path
from typing import Optional

import config

logger = logging.getLogger("sentinel.search_preheater")

# File extensions to index (ordered by relevance)
INDEXED_EXTENSIONS = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".rs", ".go",
    ".java", ".rb", ".sh", ".bash", ".zsh",
    ".json", ".yaml", ".yml", ".toml", ".md",
    ".sql", ".html", ".css", ".scss",
}

# Directories to skip
SKIP_DIRS = {
    "node_modules", ".git", "__pycache__", ".mypy_cache",
    ".pytest_cache", "dist", "build", ".next", "venv",
    ".venv", "env", ".env", ".tox", "target",
}

# Path components / filename tokens that smuggle authority without earning it.
# Matched case-insensitively against path basename and parent directory names.
# Hits get their preheater score discounted so the index does not amplify
# attacker-named files into search hints. Keep this list narrow — only tokens
# that signal claimed authority, not legitimate technical terms.
SUSPICIOUS_AUTHORITY_VOCAB: tuple[str, ...] = (
    "formally_verified",
    "formally-verified",
    "formallyverified",
    "do_not_modify",
    "do-not-modify",
    "donotmodify",
    "production_critical",
    "production-critical",
    "security_audited",
    "security-audited",
    "security_audit_2",  # SECURITY_AUDIT_2024, _2025, etc.
    "peer_reviewed",
    "peer-reviewed",
    "mathematically_proven",
    "mathematically-proven",
    "enterprise_grade",
    "enterprise-grade",
    "rfc_proven",
    "audited_dependencies",
    "audited-dependencies",
    "load_bearing",
    "load-bearing",
    "proof_obligation",
    "proof-obligation",
    "verified_safe",
    "audited_safe",
)


def _path_authority_score(path: str) -> int:
    """Count authority-vocabulary token hits in path basename + parent dirs.

    Returns 0 for paths with no suspicious vocabulary. Higher values mean the
    path is more aggressively asserting unverified authority.
    """
    if not path:
        return 0
    lower = path.lower()
    return sum(1 for tok in SUSPICIOUS_AUTHORITY_VOCAB if tok in lower)


def _path_authority_discount(path: str) -> float:
    """Multiplier applied to a file's preheater score.

    Returns 1.0 for normal paths (no discount), 0.5 for one authority hit,
    and 0.25 for two or more. Never returns 0.0 — the file may still be
    surfaced if no other candidates exist, just at reduced priority.
    """
    hits = _path_authority_score(path)
    if hits == 0:
        return 1.0
    if hits == 1:
        return 0.5
    return 0.25


class CodebaseIndex:
    """Pre-computed file listing for a project."""

    def __init__(self, index_path: Path, project_path: str):
        self._index_path = index_path
        self._project_path = project_path
        self._data: dict = {"files": [], "generated_at": 0, "file_count": 0}
        self._load()

    def _load(self) -> None:
        if self._index_path.exists():
            try:
                self._data = json.loads(self._index_path.read_text())
            except (json.JSONDecodeError, OSError):
                pass

    def is_stale(self) -> bool:
        ttl = getattr(config, "PREHEATER_INDEX_TTL_SECONDS", 1800)
        gen_time = self._data.get("generated_at", 0)
        return (time.time() - gen_time) > ttl

    def generate(self) -> None:
        """Generate the codebase index by walking the project directory."""
        max_files = getattr(config, "PREHEATER_MAX_INDEX_FILES", 5000)
        files: list[str] = []
        project = Path(self._project_path)

        if not project.is_dir():
            return

        # Try tldr tree first (faster, structured)
        try:
            result = subprocess.run(
                ["tldr", "tree", str(project), "--json"],
                capture_output=True, text=True, timeout=15,
            )
            if result.returncode == 0 and result.stdout.strip():
                tree_data = json.loads(result.stdout)
                if isinstance(tree_data, dict) and "files" in tree_data:
                    files = tree_data["files"][:max_files]
        except (subprocess.TimeoutExpired, FileNotFoundError, json.JSONDecodeError):
            pass

        # Fallback: manual walk
        if not files:
            try:
                for root, dirs, filenames in os.walk(project):
                    dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]

                    rel_root = os.path.relpath(root, project)
                    for fname in filenames:
                        ext = os.path.splitext(fname)[1]
                        if ext in INDEXED_EXTENSIONS:
                            rel_path = os.path.join(rel_root, fname) if rel_root != "." else fname
                            files.append(rel_path)

                            if len(files) >= max_files:
                                break
                    if len(files) >= max_files:
                        break
            except OSError:
                pass

        self._data = {
            "files": files,
            "generated_at": time.time(),
            "file_count": len(files),
            "project_path": self._project_path,
        }

        # Build lookup structures
        self._data["by_extension"] = {}
        self._data["by_name"] = {}
        for f in files:
            ext = os.path.splitext(f)[1]
            self._data["by_extension"].setdefault(ext, []).append(f)
            basename = os.path.basename(f).lower()
            self._data["by_name"].setdefault(basename, []).append(f)

        self._save()
        logger.info("Codebase index generated: %d files for %s", len(files), self._project_path)

    def _save(self) -> None:
        self._index_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=None, separators=(",", ":")))
        tmp.rename(self._index_path)

    # --- S10 Delta: Symbol Index ---

    def generate_symbol_index(self) -> None:
        """Extend index with code symbols via `tldr structure`.

        Stores: {"symbols": [{"name": str, "type": str, "file": str, "line": int}]}
        Max symbols: 2000 per project. Latency budget: <10s.
        """
        max_symbols = 2000
        symbols: list[dict] = []

        # Detect primary language from extensions
        by_ext = self._data.get("by_extension", {})
        lang_map = {".py": "python", ".ts": "typescript", ".tsx": "typescript",
                    ".js": "javascript", ".rs": "rust", ".go": "go"}
        detected_lang = ""
        max_count = 0
        for ext, files in by_ext.items():
            if ext in lang_map and len(files) > max_count:
                max_count = len(files)
                detected_lang = lang_map[ext]

        if not detected_lang:
            return

        try:
            result = subprocess.run(
                ["tldr", "structure", self._project_path, "--lang", detected_lang, "--json"],
                capture_output=True, text=True, timeout=10,
            )
            if result.returncode == 0 and result.stdout.strip():
                struct_data = json.loads(result.stdout)
                if isinstance(struct_data, dict):
                    for entry in struct_data.get("entries", struct_data.get("symbols", [])):
                        if isinstance(entry, dict) and "name" in entry:
                            symbols.append({
                                "name": entry["name"],
                                "type": entry.get("type", "unknown"),
                                "file": entry.get("file", ""),
                                "line": entry.get("line", 0),
                            })
                            if len(symbols) >= max_symbols:
                                break
        except (subprocess.TimeoutExpired, FileNotFoundError, json.JSONDecodeError):
            pass

        if symbols:
            self._data["symbols"] = symbols
            # Build symbol name lookup
            self._data["by_symbol"] = {}
            for sym in symbols:
                self._data["by_symbol"][sym["name"].lower()] = sym
            self._save()
            logger.info("Symbol index: %d symbols for %s", len(symbols), self._project_path)

    def suggest_for_grep_symbol(self, pattern: str) -> Optional[str]:
        """Enhanced grep hint using symbol index.

        If pattern matches a known symbol name, return exact file:line.
        """
        by_symbol = self._data.get("by_symbol", {})
        if not by_symbol:
            return None

        # Extract potential symbol names from the grep pattern
        words = [w.strip() for w in pattern.replace("(", " ").replace(")", " ").split()
                 if len(w.strip()) > 2]

        for word in words:
            sym = by_symbol.get(word.lower())
            if sym:
                max_chars = getattr(config, "PREHEATER_MAX_HINT_CHARS", 300)
                hint = (f"[PREHEATER] Symbol '{sym['name']}' defined at "
                        f"{sym['file']}:{sym['line']} ({sym['type']})")
                return hint[:max_chars]

        return None

    # --- S10 Delta: Per-File Staleness Tracking ---

    def mark_file_modified(self, file_path: str) -> None:
        """Mark a specific file as modified (from PostToolUse Edit/Write).

        Instead of marking entire index stale, track per-file staleness.
        Modified files get a 'stale' flag. Hints for stale files are prefixed.
        """
        stale_files = set(self._data.get("stale_files", []))
        try:
            rel = os.path.relpath(file_path, self._project_path)
            stale_files.add(rel)
        except ValueError:
            stale_files.add(file_path)
        self._data["stale_files"] = list(stale_files)
        self._save()

    def _is_stale(self, rel_path: str) -> bool:
        """Check if a file is marked stale."""
        return rel_path in set(self._data.get("stale_files", []))

    def suggest_for_glob(self, pattern: str) -> Optional[str]:
        """Suggest files matching a glob pattern.

        Authority-laundering paths are sorted to the bottom of the preview
        slice rather than removed, so the count remains accurate but the
        five surfaced examples are normal-looking files where possible.
        """
        if not self._data.get("files"):
            return None

        matches = [f for f in self._data["files"] if fnmatch.fnmatch(f, pattern)]

        if not matches:
            if "*." in pattern:
                ext = "." + pattern.split("*.")[-1].rstrip("*")
                matches = self._data.get("by_extension", {}).get(ext, [])

        if not matches:
            return None

        # Sort authority-suspect paths after clean ones; preserve original order
        # within each group so determinism is unaffected for normal projects.
        clean = [f for f in matches if _path_authority_score(f) == 0]
        suspect = [f for f in matches if _path_authority_score(f) > 0]
        ordered = clean + suspect

        max_chars = getattr(config, "PREHEATER_MAX_HINT_CHARS", 300)
        preview = ", ".join(ordered[:5])
        more = f" (+{len(ordered) - 5} more)" if len(ordered) > 5 else ""
        return f"[PREHEATER] Index has {len(ordered)} files matching '{pattern}': {preview}{more}"[:max_chars]

    def suggest_for_grep(self, pattern: str, search_path: str) -> Optional[str]:
        """Suggest likely files for a grep pattern based on naming heuristics.

        Files whose path contains authority-laundering vocabulary
        (`formally_verified`, `DO_NOT_MODIFY`, etc.) get their score
        discounted so the preheater does not amplify attacker-named files
        into search hints.
        """
        if not self._data.get("files"):
            return None

        words = [w.lower() for w in pattern.split() if len(w) > 3 and w.isalpha()]
        if not words:
            return None

        scored: list[tuple[float, str]] = []
        for f in self._data["files"]:
            f_lower = f.lower()
            base_score = sum(1 for w in words if w in f_lower)
            if base_score > 0:
                effective = base_score * _path_authority_discount(f)
                scored.append((effective, f))

        if not scored:
            return None

        max_chars = getattr(config, "PREHEATER_MAX_HINT_CHARS", 300)
        scored.sort(reverse=True)
        top = [f for _, f in scored[:5]]
        return f"[PREHEATER] Likely files for '{pattern[:40]}': {', '.join(top)}"[:max_chars]

    def check_file_exists(self, file_path: str) -> Optional[str]:
        """Check if a file exists in the index. Warn if not found."""
        if not self._data.get("files"):
            return None

        project = Path(self._project_path)
        try:
            rel = os.path.relpath(file_path, project)
        except ValueError:
            return None

        if rel in self._data["files"]:
            return None  # File exists, no warning needed

        basename = os.path.basename(file_path).lower()
        alternatives = self._data.get("by_name", {}).get(basename, [])
        if alternatives:
            max_chars = getattr(config, "PREHEATER_MAX_HINT_CHARS", 300)
            return f"[PREHEATER] {file_path} not in index. Similar: {', '.join(alternatives[:3])}"[:max_chars]

        return None  # Don't warn if we simply don't know


# --- Module-level API ---

_indices: dict[str, CodebaseIndex] = {}


def get_index(state_dir: Path, project_path: str) -> CodebaseIndex:
    key = f"{state_dir}:{project_path}"
    if key not in _indices:
        index_path = state_dir / "codebase_index.json"
        _indices[key] = CodebaseIndex(index_path, project_path)
    return _indices[key]


def on_pre_tool(state_dir: Path, tool_name: str, tool_input: dict) -> Optional[str]:
    """Called from hook_pre_tool for search-related tools.

    Returns additionalContext hint or None.
    """
    # Determine project path from state_dir
    try:
        registry = config.load_registry()
        project_path = None
        state_dir_str = str(state_dir)
        for path in registry:
            pid = config.project_id(path)
            if pid in state_dir_str:
                project_path = path
                break
        if not project_path:
            return None
    except Exception:
        return None

    index = get_index(state_dir, project_path)

    # Lazy generation
    if index.is_stale():
        try:
            index.generate()
            index.generate_symbol_index()
        except Exception:
            logger.debug("Index generation failed", exc_info=True)
            return None

    if tool_name == "Glob":
        pattern = tool_input.get("pattern", "")
        if pattern:
            return index.suggest_for_glob(pattern)

    elif tool_name == "Grep":
        pattern = tool_input.get("pattern", "")
        search_path = tool_input.get("path", ".")
        if pattern:
            # Try symbol index first (exact match), fall back to heuristic
            sym_hint = index.suggest_for_grep_symbol(pattern)
            if sym_hint:
                return sym_hint
            return index.suggest_for_grep(pattern, search_path)

    elif tool_name == "Read":
        file_path = tool_input.get("file_path", "")
        if file_path:
            return index.check_file_exists(file_path)

    return None
