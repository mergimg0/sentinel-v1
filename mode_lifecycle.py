"""Proactive Mode Lifecycle -- tick-based autonomous modes with cache-aware pacing.

Provides:
- Tick-based lifecycle state machine (SLEEPING -> DECIDING -> ANALYZING -> INJECTING -> REPORTING)
- Cache-aware sleep pacing (never 300s; use 270s or 1200s)
- Focus-modulated autonomy (active/idle/away confidence floors)
- Mode heartbeat tracking and staleness detection

Section 4 of SPEC_SENTINEL_V3_ARCHITECTURE.md
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field

logger = logging.getLogger("sentinel.mode_lifecycle")


# --- Session Activity Detection ---

class SessionActivity(str, Enum):
    ACTIVE = "active"    # Event received in last 30s
    IDLE = "idle"        # 30-300s since last event
    AWAY = "away"        # >300s since last event


def detect_session_activity(last_event_seconds_ago: float) -> SessionActivity:
    """Classify session activity based on time since last event."""
    if last_event_seconds_ago <= 30:
        return SessionActivity.ACTIVE
    elif last_event_seconds_ago <= 300:
        return SessionActivity.IDLE
    return SessionActivity.AWAY


# --- Mode Heartbeat ---

class ModeHeartbeat(BaseModel):
    mode: str = ""
    status_text: str = ""
    analyzing_event_id: str = ""
    session_activity: SessionActivity = SessionActivity.ACTIVE
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    is_stale: bool = False     # Set if heartbeat is >120s old


class HeartbeatRegistry:
    """Tracks mode heartbeats and detects staleness."""

    def __init__(self):
        self._heartbeats: dict[str, ModeHeartbeat] = {}

    def record(self, heartbeat: ModeHeartbeat) -> None:
        self._heartbeats[heartbeat.mode] = heartbeat

    def get(self, mode: str) -> Optional[ModeHeartbeat]:
        return self._heartbeats.get(mode)

    def get_all(self, mark_stale: bool = True) -> list[ModeHeartbeat]:
        """Return all heartbeats, optionally marking stale ones."""
        now = datetime.now(timezone.utc)
        results = []
        for hb in self._heartbeats.values():
            if mark_stale:
                age = (now - hb.timestamp).total_seconds()
                hb.is_stale = age > 120
            results.append(hb)
        return results


# --- Tick Configuration ---

class TickConfig(BaseModel):
    """Per-mode tick configuration. GRPO-tunable."""
    interval_seconds: int = 60
    confidence_floor_active: float = 0.90
    confidence_floor_idle: float = 0.80
    confidence_floor_away: float = 0.70
    max_injections_per_tick: int = 2


# --- Tick Decision Logic ---

class TickAction(str, Enum):
    CONSUME_EVENTS = "consume_events"
    SCAN_STALE_PILEUP = "scan_stale_pileup"
    REANALYZE_WEIGHTS = "reanalyze_weights"
    SPECULATIVE_ANALYSIS = "speculative_analysis"
    SLEEP = "sleep"


def decide_action(
    queue_depth: int,
    stale_count: int,
    grpo_delta: float,
    session_idle_seconds: float,
) -> TickAction:
    """Decide what to do on tick. Priority order determines action."""
    if queue_depth > 0:
        return TickAction.CONSUME_EVENTS
    if stale_count > 3:
        return TickAction.SCAN_STALE_PILEUP
    if abs(grpo_delta) > 0.05:
        return TickAction.REANALYZE_WEIGHTS
    if session_idle_seconds > 60:
        return TickAction.SPECULATIVE_ANALYSIS
    return TickAction.SLEEP


# --- Cache-Aware Pacing ---

CACHE_TTL_SECONDS = 300  # Anthropic prompt cache TTL


def compute_sleep_duration(
    queue_depth: int,
    session_activity: SessionActivity,
    last_tick_was_useful: bool,
) -> int:
    """Compute sleep duration respecting cache windows.

    Rules:
    - queue_depth > 0: 60s (stay warm, process quickly)
    - session ACTIVE + useful: 120s (frequent but not wasteful)
    - session ACTIVE + idle: 270s (stay in cache, slow down)
    - session IDLE: 270s (stay in cache window)
    - session AWAY: 1200s (20 min, accept cache miss, amortize)
    - NEVER 300s (cache miss without amortization)

    Returns: seconds, clamped to [60, 3600].
    """
    if queue_depth > 0:
        return 60
    if session_activity == SessionActivity.ACTIVE:
        return 120 if last_tick_was_useful else 270
    if session_activity == SessionActivity.IDLE:
        return 270
    return 1200  # AWAY


# --- Focus-Modulated Autonomy ---

def modulate_injection_params(
    session_activity: SessionActivity,
) -> dict:
    """Adjust injection parameters based on session activity.

    Active: conservative (high confidence, short injections)
    Idle: moderate
    Away: aggressive (low confidence, speculative allowed)
    """
    PARAMS = {
        SessionActivity.ACTIVE: {"confidence_floor": 0.90, "max_chars": 200, "allow_speculative": False},
        SessionActivity.IDLE:   {"confidence_floor": 0.80, "max_chars": 400, "allow_speculative": False},
        SessionActivity.AWAY:   {"confidence_floor": 0.70, "max_chars": 600, "allow_speculative": True},
    }
    return PARAMS[session_activity]


# --- Tick Lifecycle State Machine ---

class TickState(str, Enum):
    SLEEPING = "sleeping"
    DECIDING = "deciding"
    ANALYZING = "analyzing"
    INJECTING = "injecting"
    REPORTING = "reporting"


class ModeTickRunner:
    """Manages the tick lifecycle for a single mode."""

    def __init__(self, mode: str, tick_config: Optional[TickConfig] = None):
        self.mode = mode
        self.config = tick_config or TickConfig()
        self.state = TickState.SLEEPING
        self.last_tick_useful: bool = False
        self.ticks_since_useful: int = 0
        self.total_ticks: int = 0

    def tick(
        self,
        queue_depth: int,
        stale_count: int,
        grpo_delta: float,
        session_idle_seconds: float,
    ) -> tuple[TickAction, int]:
        """Execute one tick. Returns (action, next_sleep_seconds)."""
        self.total_ticks += 1
        self.state = TickState.DECIDING

        action = decide_action(queue_depth, stale_count, grpo_delta, session_idle_seconds)

        if action == TickAction.SLEEP:
            self.last_tick_useful = False
            self.ticks_since_useful += 1
            self.state = TickState.SLEEPING
        else:
            self.last_tick_useful = True
            self.ticks_since_useful = 0
            self.state = TickState.ANALYZING

        session_activity = detect_session_activity(session_idle_seconds)
        sleep_duration = compute_sleep_duration(
            queue_depth=queue_depth,
            session_activity=session_activity,
            last_tick_was_useful=self.last_tick_useful,
        )

        return action, sleep_duration

    def get_injection_params(self, session_idle_seconds: float) -> dict:
        """Get focus-modulated injection parameters for current session state."""
        activity = detect_session_activity(session_idle_seconds)
        return modulate_injection_params(activity)
