"""Loop Worker mission contract: Pydantic schema + filesystem persistence.

Per SPEC_LOOP_WORKER_MODE.md §A and §6 Phase 1. The mission contract is the
durable per-project source of truth for "what are we doing?" Loop Worker
itself is supervisory only (never edits code); the contract is what gives
its supervision substance across hours-to-days sessions.

State location: ``STATE_DIR/projects/<pid>/loop_worker/mission.json``.
Atomic writes: write to ``mission.json.tmp`` then ``os.replace``.
"""
from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

import config

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback for portability
    fcntl = None  # type: ignore[assignment]

# Spec §R6: rotate checkpoints.jsonl at this many lines (mirrors
# daemon_hooks.log_event:127-130 pattern). Keep the most-recent entries.
CHECKPOINT_ROTATION_LINES = 1000

# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

# Permissive token heuristic per spec §6 Phase 1: ≥ 5 alphabetic tokens of
# length ≥ 2. Avoids the over-narrow `verb-like` regex that would falsely
# reject valid missions; vague-but-valid missions are caught by D2 in Phase 3.
_TOKEN_RE = re.compile(r"[A-Za-z]{2,}")


def _enough_tokens(text: str, *, minimum: int = 5) -> bool:
    return len(_TOKEN_RE.findall(text)) >= minimum


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------


class MissionContract(BaseModel):
    """Durable per-project mission contract — see spec §A.

    User-supplied fields (10): objective, constraints, non_goals,
    acceptance_criteria, current_phase, last_verified_evidence,
    open_questions, drift_count, last_checkpoint_at, next_allowed_action.

    Auto-managed fields (5): project_id, mission_version, declared_at,
    last_updated_at, red_team_goal_id.
    """

    project_id: str
    mission_version: int = 1
    objective: str
    constraints: list[str] = Field(default_factory=list)
    non_goals: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str]
    current_phase: str
    last_verified_evidence: list[dict] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    drift_count: int = 0
    last_checkpoint_at: Optional[str] = None
    next_allowed_action: str
    declared_at: str
    last_updated_at: str
    red_team_goal_id: Optional[str] = None

    @field_validator("project_id")
    @classmethod
    def _project_id_nonempty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("project_id must be non-empty")
        return v

    @field_validator("objective")
    @classmethod
    def _objective_valid(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 20:
            raise ValueError("objective must be ≥ 20 characters")
        if not _enough_tokens(v, minimum=5):
            raise ValueError(
                "objective must contain ≥ 5 alphabetic tokens of length ≥ 2"
            )
        return v

    @field_validator("acceptance_criteria")
    @classmethod
    def _acceptance_criteria_valid(cls, v: list[str]) -> list[str]:
        cleaned = [c.strip() for c in v if isinstance(c, str) and c.strip()]
        if not cleaned:
            raise ValueError("acceptance_criteria must have ≥ 1 non-empty entry")
        for entry in cleaned:
            if len(entry) < 10:
                raise ValueError(
                    f"acceptance_criteria entry too short (< 10 chars): {entry!r}"
                )
        return cleaned

    @field_validator("constraints", "non_goals", "open_questions")
    @classmethod
    def _trim_string_list(cls, v: list[str]) -> list[str]:
        return [s.strip() for s in v if isinstance(s, str) and s.strip()]

    @field_validator("current_phase", "next_allowed_action")
    @classmethod
    def _short_str_nonempty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("required free-form string field must be non-empty")
        return v


# Fields the user is NOT permitted to override via update_mission. The auto-
# managed fields are bumped/refreshed by the handler itself.
AUTO_MANAGED_FIELDS = frozenset(
    {
        "project_id",
        "mission_version",
        "declared_at",
        "last_updated_at",
        "red_team_goal_id",
        "drift_count",
        "last_checkpoint_at",
    }
)

USER_UPDATABLE_FIELDS = frozenset(
    {
        "objective",
        "constraints",
        "non_goals",
        "acceptance_criteria",
        "current_phase",
        "next_allowed_action",
        "open_questions",
        "last_verified_evidence",
    }
)


# ---------------------------------------------------------------------------
# Checkpoint schema
# ---------------------------------------------------------------------------


class Checkpoint(BaseModel):
    """Per spec §A.Checkpoint. One line per checkpoint in checkpoints.jsonl."""

    project_id: str
    mission_version: int
    objective: str
    phase: str
    verified_progress: list[dict] = Field(default_factory=list)
    unverified_claims: list[dict] = Field(default_factory=list)
    drift_risk: Literal["low", "medium", "high"]
    drift_alerts: list[dict] = Field(default_factory=list)
    next_action: str
    stop_condition: str
    emitted_at: str

    @field_validator("project_id", "objective", "phase", "next_action", "stop_condition", "emitted_at")
    @classmethod
    def _nonempty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("checkpoint required field must be non-empty")
        return v


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def _project_dir(project_id: str) -> Path:
    return Path(config.STATE_DIR) / "projects" / config.validate_pid(project_id) / "loop_worker"


@contextmanager
def _project_lock(project_id: str):
    target_dir = _project_dir(project_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    lock_path = target_dir / ".loop_worker.lock"
    with lock_path.open("a") as lock_file:
        if fcntl is not None:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def mission_path(project_id: str) -> Path:
    return _project_dir(project_id) / "mission.json"


def load_mission(project_id: str) -> Optional[MissionContract]:
    p = mission_path(project_id)
    if not p.exists():
        return None
    with p.open() as f:
        data = json.load(f)
    return MissionContract.model_validate(data)


def save_mission(project_id: str, contract: MissionContract) -> None:
    """Atomic write: temp file + os.replace."""
    with _project_lock(project_id):
        _save_mission_unlocked(project_id, contract)


def _save_mission_unlocked(project_id: str, contract: MissionContract) -> None:
    target_dir = _project_dir(project_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "mission.json"
    tmp = target_dir / "mission.json.tmp"
    payload = contract.model_dump()
    with tmp.open("w") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, target)


def delete_mission(project_id: str) -> bool:
    p = mission_path(project_id)
    if p.exists():
        p.unlink()
        return True
    return False


# ---------------------------------------------------------------------------
# Checkpoint persistence
# ---------------------------------------------------------------------------


def checkpoints_path(project_id: str) -> Path:
    return _project_dir(project_id) / "checkpoints.jsonl"


def append_checkpoint(project_id: str, checkpoint: Checkpoint) -> None:
    """Append a checkpoint to checkpoints.jsonl. Rotate at 1000 lines (spec R6)."""
    with _project_lock(project_id):
        target_dir = _project_dir(project_id)
        target_dir.mkdir(parents=True, exist_ok=True)
        path = checkpoints_path(project_id)
        new_line = json.dumps(checkpoint.model_dump()) + "\n"

        if path.exists():
            existing = path.read_text().splitlines()
            existing = [line for line in existing if line]  # drop blanks
            if len(existing) >= CHECKPOINT_ROTATION_LINES:
                # Keep the most recent (CHECKPOINT_ROTATION_LINES - 1) so the
                # newly-emitted line lands within the cap.
                keep = existing[-(CHECKPOINT_ROTATION_LINES - 1):]
                tmp = path.with_suffix(".jsonl.tmp")
                with tmp.open("w") as f:
                    for line in keep:
                        f.write(line + "\n")
                    f.write(new_line)
                os.replace(tmp, path)
                return

        with path.open("a") as f:
            f.write(new_line)


def read_latest_checkpoint(project_id: str) -> Optional[Checkpoint]:
    path = checkpoints_path(project_id)
    if not path.exists():
        return None
    last_line: Optional[str] = None
    with path.open() as f:
        for line in f:
            line = line.strip()
            if line:
                last_line = line
    if last_line is None:
        return None
    try:
        data = json.loads(last_line)
    except json.JSONDecodeError:
        return None
    return Checkpoint.model_validate(data)


def stamp_last_checkpoint(project_id: str, when_iso: str) -> None:
    """Update mission.last_checkpoint_at without bumping mission_version."""
    with _project_lock(project_id):
        contract = load_mission(project_id)
        if contract is None:
            return
        contract.last_checkpoint_at = when_iso
        _save_mission_unlocked(project_id, contract)


def update_mission(project_id: str, body: dict[str, Any]) -> Optional[MissionContract]:
    """Load, mutate, and save a mission under one per-project lock."""
    with _project_lock(project_id):
        existing = load_mission(project_id)
        if existing is None:
            return None
        updated = apply_update(existing, body)
        _save_mission_unlocked(project_id, updated)
        return updated


def set_red_team_goal_id(
    project_id: str,
    mission_version: int,
    goal_id: Optional[str],
) -> Optional[MissionContract]:
    """Set red_team_goal_id without clobbering newer mission updates."""
    with _project_lock(project_id):
        contract = load_mission(project_id)
        if contract is None or contract.mission_version != mission_version:
            return contract
        contract.red_team_goal_id = goal_id
        _save_mission_unlocked(project_id, contract)
        return contract


# ---------------------------------------------------------------------------
# Constructors
# ---------------------------------------------------------------------------


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_new_contract(project_id: str, body: dict[str, Any]) -> MissionContract:
    """Build a fresh contract from a declare_mission body. Auto-fills auto-managed fields."""
    now = _utcnow_iso()
    payload: dict[str, Any] = {
        "project_id": project_id,
        "mission_version": 1,
        "objective": body.get("objective", ""),
        "constraints": body.get("constraints", []) or [],
        "non_goals": body.get("non_goals", []) or [],
        "acceptance_criteria": body.get("acceptance_criteria", []) or [],
        "current_phase": body.get("current_phase", ""),
        "last_verified_evidence": body.get("last_verified_evidence", []) or [],
        "open_questions": body.get("open_questions", []) or [],
        "drift_count": 0,
        "last_checkpoint_at": None,
        "next_allowed_action": body.get("next_allowed_action", ""),
        "declared_at": now,
        "last_updated_at": now,
        "red_team_goal_id": None,
    }
    return MissionContract.model_validate(payload)


def apply_update(existing: MissionContract, body: dict[str, Any]) -> MissionContract:
    """Apply a partial update body to an existing contract. Auto-bumps version."""
    data = existing.model_dump()
    for key, value in body.items():
        if key == "project":
            continue  # routing key, not a contract field
        if key in AUTO_MANAGED_FIELDS:
            continue  # ignore attempts to override auto-managed fields
        if key in USER_UPDATABLE_FIELDS:
            data[key] = value
    data["mission_version"] = existing.mission_version + 1
    data["last_updated_at"] = _utcnow_iso()
    return MissionContract.model_validate(data)
