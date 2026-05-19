"""Real-Time Cognitive Amplification -- conversational compiler + implicit rewards + GRPO bridge.

Adapts the ThinkingBlockCompiler for real-time ForgeStream conversations.
Detects implicit adopt/dismiss signals from user behavior.
Bridges real-time rewards to GRPO via synthetic Interaction objects.

Defaults OFF (requires ForgeStream). Enable via REALTIME_AMPLIFIER_ENABLED=True.

Section 7 of SPEC_THINKING_BLOCK_COMPILER.md
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field

logger = logging.getLogger("sentinel.realtime_amplifier")


# --- Reward Signal Types ---

class RewardSignalType(str, Enum):
    IMPLICIT_ADOPT = "implicit_adopt"
    IMPLICIT_DISMISS = "implicit_dismiss"
    EXPLICIT_ADOPT = "explicit_adopt"
    EXPLICIT_DISMISS = "explicit_dismiss"


class RealtimeReward(BaseModel):
    """A reward signal from real-time interaction."""
    signal_type: RewardSignalType = RewardSignalType.IMPLICIT_ADOPT
    strength: float = 0.0
    injection_id: str = ""
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    evidence: str = ""


REWARD_STRENGTHS: dict[RewardSignalType, float] = {
    RewardSignalType.IMPLICIT_ADOPT: 0.7,
    RewardSignalType.IMPLICIT_DISMISS: -0.3,
    RewardSignalType.EXPLICIT_ADOPT: 1.0,
    RewardSignalType.EXPLICIT_DISMISS: -1.0,
}


# --- Conversational Compiler ---

class ConversationalCompiler:
    """Adapts ThinkingBlockCompiler for real-time conversational text.

    Key differences:
    1. Input is user speech + Claude responses, not thinking blocks
    2. Processing must be < 200ms per utterance
    3. Receives events from ForgeStream bridge
    """

    def __init__(self, base_compiler=None):
        self._base = base_compiler

    def compile_utterance(
        self,
        text: str,
        speaker: str,
        meeting_id: str,
        timestamp: Optional[datetime] = None,
    ):
        """Compile a single utterance from real-time conversation."""
        if not self._base:
            return None

        ts = timestamp or datetime.now(timezone.utc)
        return self._base.compile_block(
            text=text,
            block_id=f"fs-{meeting_id}-{int(ts.timestamp())}",
            session_id=meeting_id,
            domain="meeting",
        )


# --- Implicit Reward Detection ---

class ImplicitRewardDetector:
    """Detects implicit adopt/dismiss signals from user behavior.

    Implicit adopt: User text references information that was surfaced.
    Detection: keyword overlap between user utterance and recent injections.

    Implicit dismiss: Information surfaced but not referenced within 60s.
    Detection: timer-based, checked on each new utterance.
    """

    def __init__(self, dismiss_timeout_seconds: int = 60):
        self._pending: list[dict] = []
        self._dismiss_timeout = dismiss_timeout_seconds

    def register_injection(self, injection_id: str, text: str) -> None:
        """Register a surfaced injection for reward tracking."""
        keywords = set(w.lower() for w in text.split() if len(w) > 4)
        self._pending.append({
            "id": injection_id,
            "text": text,
            "surfaced_at": datetime.now(timezone.utc),
            "keywords": keywords,
        })

    def check_utterance(self, utterance: str) -> list[RealtimeReward]:
        """Check if user utterance references any pending injection."""
        rewards: list[RealtimeReward] = []
        now = datetime.now(timezone.utc)
        utterance_words = set(w.lower() for w in utterance.split() if len(w) > 4)

        remaining = []
        for inj in self._pending:
            age = (now - inj["surfaced_at"]).total_seconds()

            # Check for implicit adoption (keyword overlap >= 3)
            overlap = len(utterance_words & inj["keywords"])
            if overlap >= 3:
                rewards.append(RealtimeReward(
                    signal_type=RewardSignalType.IMPLICIT_ADOPT,
                    strength=REWARD_STRENGTHS[RewardSignalType.IMPLICIT_ADOPT],
                    injection_id=inj["id"],
                    evidence=f"{overlap} keyword overlap",
                ))
                continue

            # Check for implicit dismissal (timeout)
            if age > self._dismiss_timeout:
                rewards.append(RealtimeReward(
                    signal_type=RewardSignalType.IMPLICIT_DISMISS,
                    strength=REWARD_STRENGTHS[RewardSignalType.IMPLICIT_DISMISS],
                    injection_id=inj["id"],
                    evidence=f"ignored for {age:.0f}s",
                ))
                continue

            remaining.append(inj)

        self._pending = remaining
        return rewards

    @property
    def pending_count(self) -> int:
        return len(self._pending)


# --- Real-Time GRPO Bridge ---

class RealtimeGRPOBridge:
    """Bridges real-time reward signals to the GRPO engine.

    Standard GRPO tunes every 3 turns with 30-interaction window.
    Real-time mode: tunes after every 3 reward signals.

    Integration: Creates synthetic Interaction objects from rewards,
    feeds them to GRPO via GRPO_ACCEPTED_SOURCES={"hooks", "autonomous"}.
    """

    def __init__(self, buffer_size: int = 3):
        self._reward_buffer: list[RealtimeReward] = []
        self._buffer_max = buffer_size
        self._last_tune_at: Optional[datetime] = None

    def ingest_reward(self, reward: RealtimeReward) -> Optional[dict]:
        """Ingest a reward signal. Returns new weights if tuned, None otherwise."""
        self._reward_buffer.append(reward)
        if len(self._reward_buffer) >= self._buffer_max:
            return self._trigger_tune()
        return None

    def _trigger_tune(self) -> dict:
        """Convert buffered rewards to GRPO input and trigger tune.

        Returns: synthetic interaction data (for the caller to feed to GRPO).
        """
        mean_strength = sum(r.strength for r in self._reward_buffer) / len(self._reward_buffer)
        quality = max(0.0, min(1.0, 0.5 + mean_strength * 0.5))

        adopted = [
            {"mode": "forgestream_meta", "text": r.evidence, "explicit": False}
            for r in self._reward_buffer if r.strength > 0
        ]
        dismissed = [
            {"mode": "forgestream_meta", "text": r.evidence, "explicit": False}
            for r in self._reward_buffer if r.strength < 0
        ]

        interaction_data = {
            "source_system": "autonomous",
            "response_quality": quality,
            "insights_adopted": adopted,
            "insights_dismissed": dismissed,
            "reward_count": len(self._reward_buffer),
        }

        self._reward_buffer = []
        self._last_tune_at = datetime.now(timezone.utc)

        logger.info("Realtime GRPO tune: quality=%.2f, adopted=%d, dismissed=%d",
                     quality, len(adopted), len(dismissed))
        return interaction_data

    @property
    def buffered_count(self) -> int:
        return len(self._reward_buffer)

    def status(self) -> dict:
        return {
            "rewards_buffered": self.buffered_count,
            "last_tune_at": self._last_tune_at.isoformat() if self._last_tune_at else None,
        }
