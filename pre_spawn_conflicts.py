"""Pre-spawn conflict detection — check conflicts BEFORE spawning workers.

Currently graduation_tracker.py checks conflicts at merge time (too late).
This moves conflict detection to BEFORE spawn.

Integration: hive_orchestrator.py:decide() — call pre_spawn_conflict_check()
before returning a spec. Also checks transitive dependencies.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

import config

logger = logging.getLogger("sentinel")


@dataclass
class ConflictResult:
    has_conflicts: bool = False
    direct_conflicts: list[str] = field(default_factory=list)   # file paths
    transitive_conflicts: list[str] = field(default_factory=list)  # via imports
    conflicting_workers: list[str] = field(default_factory=list)


def pre_spawn_conflict_check(
    spec_files: list[str],
    active_workers: list[dict],
) -> ConflictResult:
    """Check if a spec's target files conflict with active workers.

    spec_files: list of file paths the new spec intends to modify.
    active_workers: list of dicts with "files" key (from worker_registry).
    """
    result = ConflictResult()
    spec_set = set(spec_files)

    for worker in active_workers:
        worker_files = set(worker.get("files", []))
        worker_id = worker.get("worker_id", worker.get("id", "unknown"))

        # Direct conflicts: same file
        direct = spec_set & worker_files
        if direct:
            result.has_conflicts = True
            result.direct_conflicts.extend(direct)
            result.conflicting_workers.append(worker_id)

    # Transitive dependency check via import graph
    result.transitive_conflicts = _check_transitive_deps(spec_files, active_workers)
    if result.transitive_conflicts:
        result.has_conflicts = True

    return result


def _check_transitive_deps(
    spec_files: list[str],
    active_workers: list[dict],
) -> list[str]:
    """Check for transitive conflicts via Python imports.

    Worker A edits daemon_hooks.py directly.
    Worker B's target imports daemon_hooks.
    → Transitive conflict: B depends on A's output.
    """
    conflicts = []

    # Get basenames of worker files for import matching
    worker_file_basenames: set[str] = set()
    for worker in active_workers:
        for f in worker.get("files", []):
            basename = Path(f).stem  # e.g., "daemon_hooks" from "daemon_hooks.py"
            worker_file_basenames.add(basename)

    # Check if spec files import any worker-claimed modules
    for spec_file in spec_files:
        spec_path = Path(spec_file)
        if not spec_path.exists() or not spec_path.suffix == ".py":
            continue
        try:
            content = spec_path.read_text()
            for line in content.split("\n"):
                line = line.strip()
                if line.startswith("import ") or line.startswith("from "):
                    # Extract module name
                    parts = line.split()
                    if len(parts) >= 2:
                        module = parts[1].split(".")[0]
                        if module in worker_file_basenames:
                            conflicts.append(f"{spec_file} imports {module} (active worker)")
        except Exception:
            continue

    return conflicts


@dataclass
class TrustLevel:
    """Graduated trust for worker verification depth."""
    level: int = 0          # 0-3
    successes: int = 0
    failures: int = 0
    description: str = ""

    LEVEL_DESCRIPTIONS = {
        0: "New worker: full sandbox — all 6 layers, human approval",
        1: "After 3 successes: sandbox auto-approves if all layers pass",
        2: "After 10 successes: reduced sandbox — layers 3-5 only",
        3: "Overnight mode: layer 3 only (tests), batch review",
    }

    @classmethod
    def compute(cls, successes: int, failures: int) -> "TrustLevel":
        if successes >= 20 and failures <= 1:
            level = 3  # Overnight mode: tests only, batch review
        elif successes >= 10 and failures <= 1:
            level = 2
        elif successes >= 3 and failures == 0:
            level = 1
        else:
            level = 0
        return cls(
            level=level,
            successes=successes,
            failures=failures,
            description=cls.LEVEL_DESCRIPTIONS.get(level, ""),
        )

    def verification_layers(self) -> list[str]:
        """Which verification layers to run at this trust level."""
        if self.level == 0:
            return ["syntax", "structure", "tests", "grpo_sim", "delivery_sim", "lean4"]
        if self.level == 1:
            return ["syntax", "structure", "tests", "grpo_sim", "delivery_sim", "lean4"]
        if self.level == 2:
            return ["tests", "grpo_sim", "delivery_sim"]
        return ["tests"]


class TrustTracker:
    """Track worker trust levels across sessions.

    Persists to state/trust_levels.json.
    Integration: graduation_tracker.py selects verification depth based on trust.
    """

    def __init__(self, state_dir: Path | None = None):
        self.path = (state_dir or config.STATE_DIR) / "trust_levels.json"
        self._data = self._load()

    def _load(self) -> dict:
        if self.path.exists():
            try:
                return json.loads(self.path.read_text())
            except json.JSONDecodeError:
                return {}
        return {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self._data, indent=2))

    def get_trust(self, worker_type: str = "default") -> TrustLevel:
        """Get trust level for a worker type."""
        entry = self._data.get(worker_type, {"successes": 0, "failures": 0})
        return TrustLevel.compute(entry.get("successes", 0), entry.get("failures", 0))

    def record_success(self, worker_type: str = "default") -> None:
        if worker_type not in self._data:
            self._data[worker_type] = {"successes": 0, "failures": 0}
        self._data[worker_type]["successes"] += 1
        self._save()

    def record_failure(self, worker_type: str = "default") -> None:
        if worker_type not in self._data:
            self._data[worker_type] = {"successes": 0, "failures": 0}
        self._data[worker_type]["failures"] += 1
        self._save()
