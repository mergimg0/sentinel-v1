"""Per-session state for red_team. Per arch-spec §F.4.

Holds goal_context, audit_log ring buffer, RAG cache, reentrancy depth,
rate-limit counters. One instance per (project_id, slot) for in-project mode,
or per `standalone-{uuid}` for standalone.

Persistence: ~/.claude/state/sentinel/red_team_sessions.json (atomic-rename JSON).
JSON-only — no binary serialization formats (security + forensic readability).
Survives daemon restart with goal_context preserved (TTL applies).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from red_team_models import RedTeamBlock

logger = logging.getLogger("sentinel.red_team.session")

GOAL_TTL = timedelta(hours=6)
AUDIT_LOG_RING = 256
RAG_CACHE_TTL_SECONDS = 600


@dataclass
class GoalContext:
    text: str
    goal_id: str
    declared_at: datetime
    last_updated: datetime
    proposal_chain: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "goal_id": self.goal_id,
            "declared_at": self.declared_at.isoformat(),
            "last_updated": self.last_updated.isoformat(),
            "proposal_chain": list(self.proposal_chain),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> GoalContext:
        return cls(
            text=d["text"],
            goal_id=d["goal_id"],
            declared_at=datetime.fromisoformat(d["declared_at"]),
            last_updated=datetime.fromisoformat(d["last_updated"]),
            proposal_chain=list(d.get("proposal_chain", [])),
        )


@dataclass
class RedTeamSession:
    """Per-session state. Identified by `(project_id, slot)` or `standalone-{uuid}`."""

    session_id: str
    project_id: str
    invocation_context: str
    goal_context: Optional[GoalContext] = None
    audit_log: deque = field(default_factory=lambda: deque(maxlen=AUDIT_LOG_RING))
    reentrancy_depth: int = 0
    claims_verified_this_turn: int = 0
    last_turn_id: int = 0
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    rag_cache: dict[str, tuple[datetime, list[dict]]] = field(default_factory=dict)
    last_active: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def is_initialized(self) -> bool:
        return (
            self.goal_context is not None
            or self.invocation_context == "standalone_no_goal"
        )

    def is_goal_stale(self) -> bool:
        if not self.goal_context:
            return True
        return (
            datetime.now(timezone.utc) - self.goal_context.last_updated
        ) > GOAL_TTL

    def reset_turn(self, new_turn_id: int) -> None:
        if new_turn_id != self.last_turn_id:
            self.claims_verified_this_turn = 0
            self.last_turn_id = new_turn_id

    def begin_reentrancy(self) -> bool:
        if self.reentrancy_depth >= 1:
            return False
        self.reentrancy_depth += 1
        return True

    def end_reentrancy(self) -> None:
        if self.reentrancy_depth > 0:
            self.reentrancy_depth -= 1

    def append_audit(self, block: RedTeamBlock) -> None:
        self.audit_log.append(block)
        self.last_active = datetime.now(timezone.utc)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "project_id": self.project_id,
            "invocation_context": self.invocation_context,
            "goal_context": self.goal_context.to_dict() if self.goal_context else None,
            "reentrancy_depth": self.reentrancy_depth,
            "last_turn_id": self.last_turn_id,
            "last_active": self.last_active.isoformat(),
            # audit_log + rag_cache + lock are NOT persisted (in-memory only)
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RedTeamSession:
        goal = (
            GoalContext.from_dict(d["goal_context"])
            if d.get("goal_context")
            else None
        )
        return cls(
            session_id=d["session_id"],
            project_id=d["project_id"],
            invocation_context=d["invocation_context"],
            goal_context=goal,
            reentrancy_depth=int(d.get("reentrancy_depth", 0)),
            last_turn_id=int(d.get("last_turn_id", 0)),
            last_active=datetime.fromisoformat(
                d.get("last_active", datetime.now(timezone.utc).isoformat())
            ),
        )


class SessionRegistry:
    """Process-level map of session_id → RedTeamSession.

    Backed by on-disk JSON at `state_dir / red_team_sessions.json`
    (atomic-rename) — survives daemon restart with goal_context preserved
    (TTL still applies).
    """

    def __init__(self, state_dir: Path) -> None:
        self._state_dir = state_dir
        self._path = state_dir / "red_team_sessions.json"
        self._sessions: dict[str, RedTeamSession] = {}
        self._registry_lock = asyncio.Lock()
        self._load_from_disk()

    def _load_from_disk(self) -> None:
        if not self._path.exists():
            return
        try:
            with self._path.open() as f:
                payload = json.load(f)
            for sid, raw in payload.get("sessions", {}).items():
                try:
                    self._sessions[sid] = RedTeamSession.from_dict(raw)
                except (KeyError, ValueError) as e:
                    logger.error("session_corrupt session_id=%s: %s", sid, e)
        except (json.JSONDecodeError, OSError) as e:
            logger.error("session_registry load error: %s", e)

    async def get_or_create(
        self,
        session_id: str,
        project_id: str,
        invocation_context: str,
    ) -> RedTeamSession:
        async with self._registry_lock:
            session = self._sessions.get(session_id)
            if session is None:
                session = RedTeamSession(
                    session_id=session_id,
                    project_id=project_id,
                    invocation_context=invocation_context,
                )
                self._sessions[session_id] = session
            return session

    async def evict_stale(self, max_idle: timedelta = timedelta(hours=24)) -> int:
        """Periodic eviction; called from daemon background task. Returns evicted count."""
        threshold = datetime.now(timezone.utc) - max_idle
        async with self._registry_lock:
            stale = [
                sid for sid, s in self._sessions.items()
                if s.last_active < threshold
            ]
            for sid in stale:
                del self._sessions[sid]
            return len(stale)

    async def checkpoint(self) -> None:
        """Atomic-rename JSON persistence of all sessions."""
        async with self._registry_lock:
            payload = {
                "sessions": {
                    sid: s.to_dict() for sid, s in self._sessions.items()
                },
                "checkpointed_at": datetime.now(timezone.utc).isoformat(),
            }
        # Atomic write outside the lock (the snapshot is taken under lock)
        self._state_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            prefix=".red_team_sessions-", suffix=".json", dir=self._state_dir
        )
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(payload, f, indent=2, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self._path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def __contains__(self, session_id: str) -> bool:
        return session_id in self._sessions

    def __len__(self) -> int:
        return len(self._sessions)
