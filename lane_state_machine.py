"""Lane Event State Machine -- formal lifecycle for Hive workers.

Models CC's lane_events.rs + worker_boot.rs as a Python state machine.
Each worker transitions through typed states with guarded transitions.
Invalid transitions are rejected (no more ad-hoc status strings).

State diagram:

  SPAWNING -> TRUST_REQUIRED -> READY_FOR_PROMPT -> RUNNING
      |              |                    |              |
      v              v                    v              v
   FAILED         FAILED              FAILED        FINISHED
                                                       |
                                       +---------------+
                                       v               v
                                   BLOCKED         GRADUATED
                                       |               |
                                       v               v
                                   SUPERSEDED      MERGED
                                                       |
                                                       v
                                                   RECONCILED

Integration:
  - hive_orchestrator.py: Replace string statuses with state machine
  - worker_registry.py: Store LaneState enum values instead of strings
  - graduation_tracker.py: Gate on LaneState.FINISHED before verification
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Optional

logger = logging.getLogger("sentinel.lane")


class LaneState(str, Enum):
    """Worker lifecycle states -- mirrors CC's LaneEventName + WorkerStatus."""
    SPAWNING = "spawning"
    TRUST_REQUIRED = "trust_required"
    READY_FOR_PROMPT = "ready_for_prompt"
    RUNNING = "running"
    FINISHED = "finished"
    FAILED = "failed"
    BLOCKED = "blocked"
    GRADUATED = "graduated"
    MERGED = "merged"
    RECONCILED = "reconciled"
    SUPERSEDED = "superseded"
    PENDING_APPROVAL = "pending_approval"


class FailureClass(str, Enum):
    """Failure classification -- mirrors CC's LaneFailureClass."""
    PROMPT_DELIVERY = "prompt_delivery"
    TRUST_GATE = "trust_gate"
    BRANCH_DIVERGENCE = "branch_divergence"
    COMPILE = "compile"
    TEST = "test"
    WORKSPACE_MISMATCH = "workspace_mismatch"
    TIMEOUT = "timeout"
    INFRA = "infra"


class LaneEvent:
    """A typed event in the worker lifecycle."""

    def __init__(self, worker_id: str, from_state: LaneState,
                 to_state: LaneState, failure_class: Optional[FailureClass] = None,
                 metadata: Optional[dict] = None):
        self.worker_id = worker_id
        self.from_state = from_state
        self.to_state = to_state
        self.failure_class = failure_class
        self.metadata = metadata or {}
        self.ts = datetime.now(timezone.utc).isoformat()

    def to_dict(self) -> dict:
        d: dict = {
            "worker_id": self.worker_id,
            "from_state": self.from_state.value,
            "to_state": self.to_state.value,
            "ts": self.ts,
        }
        if self.failure_class:
            d["failure_class"] = self.failure_class.value
        if self.metadata:
            d["metadata"] = self.metadata
        return d


# --- Transition Guards ---

VALID_TRANSITIONS: dict[LaneState, set[LaneState]] = {
    LaneState.SPAWNING: {LaneState.TRUST_REQUIRED, LaneState.READY_FOR_PROMPT, LaneState.FAILED},
    LaneState.TRUST_REQUIRED: {LaneState.READY_FOR_PROMPT, LaneState.FAILED},
    LaneState.READY_FOR_PROMPT: {LaneState.RUNNING, LaneState.FAILED},
    LaneState.RUNNING: {LaneState.FINISHED, LaneState.FAILED},
    LaneState.FINISHED: {LaneState.BLOCKED, LaneState.GRADUATED, LaneState.PENDING_APPROVAL, LaneState.FAILED},
    LaneState.BLOCKED: {LaneState.SUPERSEDED, LaneState.GRADUATED, LaneState.FAILED},
    LaneState.GRADUATED: {LaneState.MERGED, LaneState.FAILED},
    LaneState.MERGED: {LaneState.RECONCILED, LaneState.FAILED},
    LaneState.PENDING_APPROVAL: {LaneState.GRADUATED, LaneState.SUPERSEDED, LaneState.FAILED},
    LaneState.RECONCILED: set(),
    LaneState.SUPERSEDED: set(),
    LaneState.FAILED: set(),
}


def is_valid_transition(from_state: LaneState, to_state: LaneState) -> bool:
    return to_state in VALID_TRANSITIONS.get(from_state, set())


def is_terminal(state: LaneState) -> bool:
    return not VALID_TRANSITIONS.get(state, set())


# --- Recovery Recipes ---

class EscalationPolicy(str, Enum):
    ALERT_HUMAN = "alert_human"
    LOG_AND_CONTINUE = "log_and_continue"
    ABORT = "abort"


RECOVERY_RECIPES: dict[FailureClass, dict] = {
    FailureClass.PROMPT_DELIVERY: {
        "recipe": "redirect_prompt_to_agent",
        "max_attempts": 2,
        "escalation": EscalationPolicy.LOG_AND_CONTINUE,
    },
    FailureClass.TRUST_GATE: {
        "recipe": "accept_trust_prompt",
        "max_attempts": 1,
        "escalation": EscalationPolicy.ALERT_HUMAN,
    },
    FailureClass.BRANCH_DIVERGENCE: {
        "recipe": "rebase_branch",
        "max_attempts": 2,
        "escalation": EscalationPolicy.ALERT_HUMAN,
    },
    FailureClass.COMPILE: {
        "recipe": "clean_build",
        "max_attempts": 3,
        "escalation": EscalationPolicy.LOG_AND_CONTINUE,
    },
    FailureClass.TEST: {
        "recipe": "retry_tests",
        "max_attempts": 2,
        "escalation": EscalationPolicy.LOG_AND_CONTINUE,
    },
    FailureClass.WORKSPACE_MISMATCH: {
        "recipe": "recreate_worktree",
        "max_attempts": 1,
        "escalation": EscalationPolicy.ABORT,
    },
    FailureClass.TIMEOUT: {
        "recipe": "kill_and_retry",
        "max_attempts": 1,
        "escalation": EscalationPolicy.LOG_AND_CONTINUE,
    },
    FailureClass.INFRA: {
        "recipe": "restart_worker",
        "max_attempts": 2,
        "escalation": EscalationPolicy.ABORT,
    },
}

SENTINEL_RECOVERY_RECIPES: dict[str, dict] = {
    "injection_delivery_failure": {
        "recipe": "retry_next_turn",
        "max_attempts": 3,
        "escalation": EscalationPolicy.LOG_AND_CONTINUE,
    },
    "grpo_divergence": {
        "recipe": "reset_to_last_stable",
        "max_attempts": 1,
        "escalation": EscalationPolicy.ALERT_HUMAN,
    },
    "worker_crash": {
        "recipe": "shadow_recovery_rebase",
        "max_attempts": 2,
        "escalation": EscalationPolicy.LOG_AND_CONTINUE,
    },
    "daemon_oom": {
        "recipe": "rotate_logs_restart",
        "max_attempts": 1,
        "escalation": EscalationPolicy.ABORT,
    },
    "mode_terminal_stuck": {
        "recipe": "consume_and_reset",
        "max_attempts": 2,
        "escalation": EscalationPolicy.LOG_AND_CONTINUE,
    },
    "sandbox_corruption": {
        "recipe": "fork_from_clean_state",
        "max_attempts": 1,
        "escalation": EscalationPolicy.ABORT,
    },
}


class WorkerLane:
    """State machine for a single Hive worker's lifecycle."""

    def __init__(self, worker_id: str, spec_id: str = "",
                 worktree_path: str = "", branch: str = ""):
        self.worker_id = worker_id
        self.spec_id = spec_id
        self.worktree_path = worktree_path
        self.branch = branch
        self.state = LaneState.SPAWNING
        self.failure_class: Optional[FailureClass] = None
        self.events: list[LaneEvent] = []
        self.recovery_attempts: dict[str, int] = {}
        self.created_at = datetime.now(timezone.utc).isoformat()
        self.pid: int = 0
        self.tokens_used: int = 0
        self.metadata: dict = {}

    def transition(self, to_state: LaneState,
                   failure_class: Optional[FailureClass] = None,
                   metadata: Optional[dict] = None) -> LaneEvent:
        """Execute a state transition with guard checking."""
        if not is_valid_transition(self.state, to_state):
            raise ValueError(
                f"Invalid transition: {self.state.value} -> {to_state.value} "
                f"for worker {self.worker_id}. "
                f"Valid targets: {[s.value for s in VALID_TRANSITIONS.get(self.state, set())]}"
            )

        event = LaneEvent(
            worker_id=self.worker_id,
            from_state=self.state,
            to_state=to_state,
            failure_class=failure_class,
            metadata=metadata,
        )
        self.events.append(event)
        self.state = to_state
        if failure_class:
            self.failure_class = failure_class

        logger.info("Lane %s: %s -> %s%s",
                     self.worker_id,
                     event.from_state.value,
                     to_state.value,
                     f" ({failure_class.value})" if failure_class else "")
        return event

    def fail(self, failure_class: FailureClass, metadata: Optional[dict] = None) -> LaneEvent:
        """Convenience: transition to FAILED with failure classification."""
        return self.transition(LaneState.FAILED, failure_class=failure_class, metadata=metadata)

    def get_recovery(self) -> Optional[dict]:
        """Get the recovery recipe for the current failure, if applicable."""
        if self.state != LaneState.FAILED or not self.failure_class:
            return None

        recipe = RECOVERY_RECIPES.get(self.failure_class)
        if not recipe:
            return None

        attempts = self.recovery_attempts.get(self.failure_class.value, 0)
        if attempts >= recipe["max_attempts"]:
            return {"action": "escalate", "policy": recipe["escalation"].value}

        self.recovery_attempts[self.failure_class.value] = attempts + 1
        return {"action": "recover", "recipe": recipe["recipe"], "attempt": attempts + 1}

    def is_terminal(self) -> bool:
        return is_terminal(self.state)

    def to_dict(self) -> dict:
        return {
            "worker_id": self.worker_id,
            "spec_id": self.spec_id,
            "state": self.state.value,
            "failure_class": self.failure_class.value if self.failure_class else None,
            "worktree_path": self.worktree_path,
            "branch": self.branch,
            "pid": self.pid,
            "tokens_used": self.tokens_used,
            "created_at": self.created_at,
            "event_count": len(self.events),
            "recovery_attempts": self.recovery_attempts,
            "metadata": self.metadata,
        }


class LaneRegistry:
    """Registry of all worker lanes with persistence and event logging."""

    def __init__(self, state_dir: Path):
        self._state_dir = state_dir
        self._lanes: dict[str, WorkerLane] = {}
        self._event_log = state_dir / "lane_events.jsonl"
        self._load()

    def _load(self) -> None:
        lanes_path = self._state_dir / "active_lanes.json"
        if not lanes_path.exists():
            return
        try:
            data = json.loads(lanes_path.read_text())
            for entry in data:
                lane = WorkerLane(
                    worker_id=entry["worker_id"],
                    spec_id=entry.get("spec_id", ""),
                    worktree_path=entry.get("worktree_path", ""),
                    branch=entry.get("branch", ""),
                )
                state_str = entry.get("state", "spawning")
                try:
                    lane.state = LaneState(state_str)
                except ValueError:
                    lane.state = LaneState.FAILED
                lane.pid = entry.get("pid", 0)
                lane.tokens_used = entry.get("tokens_used", 0)
                lane.created_at = entry.get("created_at", "")
                fc = entry.get("failure_class")
                if fc:
                    try:
                        lane.failure_class = FailureClass(fc)
                    except ValueError:
                        pass
                lane.recovery_attempts = entry.get("recovery_attempts", {})
                if not lane.is_terminal():
                    self._lanes[lane.worker_id] = lane
        except (json.JSONDecodeError, KeyError):
            pass

    def _persist(self) -> None:
        lanes_path = self._state_dir / "active_lanes.json"
        lanes_path.parent.mkdir(parents=True, exist_ok=True)
        data = [lane.to_dict() for lane in self._lanes.values() if not lane.is_terminal()]
        tmp = lanes_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=None, separators=(",", ":")))
        tmp.rename(lanes_path)

    def _log_event(self, event: LaneEvent) -> None:
        self._event_log.parent.mkdir(parents=True, exist_ok=True)
        with self._event_log.open("a") as f:
            f.write(json.dumps(event.to_dict()) + "\n")

    def create(self, worker_id: str, spec_id: str = "",
               worktree_path: str = "", branch: str = "") -> WorkerLane:
        lane = WorkerLane(worker_id, spec_id, worktree_path, branch)
        self._lanes[worker_id] = lane
        self._persist()
        return lane

    def get(self, worker_id: str) -> Optional[WorkerLane]:
        return self._lanes.get(worker_id)

    def transition(self, worker_id: str, to_state: LaneState,
                   failure_class: Optional[FailureClass] = None,
                   metadata: Optional[dict] = None) -> Optional[LaneEvent]:
        lane = self._lanes.get(worker_id)
        if not lane:
            logger.warning("Lane %s not found for transition to %s", worker_id, to_state.value)
            return None
        event = lane.transition(to_state, failure_class, metadata)
        self._log_event(event)
        self._persist()
        return event

    def list_active(self) -> list[WorkerLane]:
        return [lane for lane in self._lanes.values() if not lane.is_terminal()]

    def list_by_state(self, state: LaneState) -> list[WorkerLane]:
        return [lane for lane in self._lanes.values() if lane.state == state]

    def count_active(self) -> int:
        return len(self.list_active())

    def cleanup_terminal(self) -> int:
        terminal = [wid for wid, lane in self._lanes.items() if lane.is_terminal()]
        for wid in terminal:
            del self._lanes[wid]
        if terminal:
            self._persist()
        return len(terminal)

    def detect_orphans(self) -> list[WorkerLane]:
        orphans = []
        for lane in self.list_active():
            if lane.pid > 0:
                try:
                    os.kill(lane.pid, 0)
                except OSError:
                    orphans.append(lane)
        return orphans

    def read_events(self, n: int = 50) -> list[dict]:
        if not self._event_log.exists():
            return []
        lines = self._event_log.read_text().strip().split("\n")
        events = []
        for line in reversed(lines):
            if line.strip():
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            if len(events) >= n:
                break
        return list(reversed(events))
