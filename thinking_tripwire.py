"""Thinking Length Tripwire -- the only real-time cognitive load measurement.

When the thinking proxy detects a block exceeding length thresholds, it
queues metacognitive interventions for the NEXT tool call. This fires
1-3 tool calls earlier than the "3+ corrections" lagging indicator.

Integration:
    - thinking_proxy.py calls evaluate_block() after each block completes
    - daemon_hooks.py /hook/thinking_capture calls evaluate_block()
    - Queued interventions are delivered via hook_pre_tool additionalContext

Thresholds (empirically derived from 1,777 thinking blocks):
    - 3K chars:  58% struggle rate -> "extended reasoning" flag
    - 5K chars:  ~75% struggle rate (interpolated) -> decomposition prompt
    - 10K chars: 88% struggle rate -> multi-mode escalation

SOS framing:
    - This is a Constraint Preservation operation (Axiom 3).
      The tripwire adds an early-warning constraint C_tripwire.
      If C(pi) holds (safety constraints met), then C(delta(pi)) also holds
      because the tripwire only adds advisory context, never mutates inputs.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import config

logger = logging.getLogger("sentinel.thinking_tripwire")


class ThinkingTripwire:
    """Evaluates thinking block length and queues metacognitive interventions."""

    def __init__(self, state_dir: Path):
        self._state_dir = state_dir
        self._queue_path = state_dir / "tripwire_queue.json"
        self._history_path = state_dir / "tripwire_history.jsonl"

    def _read_queue(self) -> list[dict]:
        if self._queue_path.exists():
            try:
                return json.loads(self._queue_path.read_text())
            except (json.JSONDecodeError, OSError):
                pass
        return []

    def _write_queue(self, queue: list[dict]) -> None:
        self._queue_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._queue_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(queue))
        tmp.rename(self._queue_path)

    def evaluate_block(self, block_length: int, turn: int,
                       session_id: str, model: str = "") -> Optional[str]:
        """Evaluate a completed thinking block and queue intervention if needed.

        Returns the severity level ("extended", "struggling", "critical") or None.
        """
        threshold_extended = getattr(config, "TRIPWIRE_THRESHOLD_EXTENDED", 3_000)
        threshold_struggling = getattr(config, "TRIPWIRE_THRESHOLD_STRUGGLING", 5_000)
        threshold_critical = getattr(config, "TRIPWIRE_THRESHOLD_CRITICAL", 10_000)

        if block_length < threshold_extended:
            return None

        if block_length >= threshold_critical:
            severity = "critical"
            message = (
                f"[TRIPWIRE] Your last reasoning block was {block_length:,} chars "
                f"(88% of blocks this long contain struggle signals). "
                f"Consider: (1) Break the problem into 3 sub-problems. "
                f"(2) State what you know vs what you're uncertain about. "
                f"(3) Pick the simplest sub-problem and solve it first."
            )
        elif block_length >= threshold_struggling:
            severity = "struggling"
            message = (
                f"[TRIPWIRE] Extended reasoning detected ({block_length:,} chars). "
                f"If you're going in circles, try stepping up one level of abstraction: "
                f"what is the CORE pattern here?"
            )
        else:
            severity = "extended"
            message = (
                f"[TRIPWIRE] Extended reasoning ({block_length:,} chars). "
                f"Quick check: are you re-verifying something you already know?"
            )

        cooldown = getattr(config, "TRIPWIRE_COOLDOWN_TURNS", 3)
        max_queued = getattr(config, "TRIPWIRE_MAX_QUEUED", 2)

        queue = self._read_queue()
        if queue:
            last_turn = max(q.get("queued_at_turn", 0) for q in queue)
            if turn - last_turn < cooldown:
                logger.debug("Tripwire cooldown: %d turns since last queue", turn - last_turn)
                return severity

        entry = {
            "severity": severity,
            "message": message,
            "block_length": block_length,
            "queued_at_turn": turn,
            "session_id": session_id,
            "ts": datetime.now(timezone.utc).isoformat(),
        }

        if len(queue) >= max_queued:
            queue = queue[-max_queued + 1:]
        queue.append(entry)
        self._write_queue(queue)

        # Log to history
        self._history_path.parent.mkdir(parents=True, exist_ok=True)
        with self._history_path.open("a") as f:
            f.write(json.dumps(entry) + "\n")

        logger.info("Tripwire %s: %d chars at turn %d", severity, block_length, turn)
        return severity

    def drain_queue(self, current_turn: int) -> Optional[str]:
        """Drain the next queued intervention. Called from hook_pre_tool.

        Returns additionalContext string or None.
        """
        queue = self._read_queue()
        if not queue:
            return None

        # Take the most severe entry
        entry = max(queue, key=lambda q: q.get("block_length", 0))
        queue.remove(entry)
        self._write_queue(queue)

        return entry["message"]

    def stats(self) -> dict:
        """Return tripwire statistics."""
        queue = self._read_queue()
        history_count = 0
        if self._history_path.exists():
            history_count = sum(1 for _ in self._history_path.open())
        return {
            "queued": len(queue),
            "total_triggered": history_count,
        }


# --- Module-level API ---

_tripwires: dict[str, ThinkingTripwire] = {}


def get_tripwire(state_dir: Path) -> ThinkingTripwire:
    key = str(state_dir)
    if key not in _tripwires:
        _tripwires[key] = ThinkingTripwire(state_dir)
    return _tripwires[key]


def on_thinking_capture(state_dir: Path, block_length: int,
                        turn: int, session_id: str, model: str = "") -> Optional[str]:
    """Called from /hook/thinking_capture endpoint."""
    tw = get_tripwire(state_dir)
    return tw.evaluate_block(block_length, turn, session_id, model)


def drain_for_pre_tool(state_dir: Path, current_turn: int) -> Optional[str]:
    """Called from hook_pre_tool to deliver queued tripwire interventions."""
    tw = get_tripwire(state_dir)
    return tw.drain_queue(current_turn)


# --- S9 Delta: GRPO Signal Integration ---

def thinking_efficiency_signal(block_length: int) -> float:
    """Compute thinking efficiency for GRPO scoring.

    thinking_efficiency = 1.0 - min(1.0, block_length / 10_000)

    Biases GRPO toward injection strategies that REDUCE thinking block length.
    Integrated into scoring.py:score_previous_interaction() as a negative signal.

    Range: [0.0, 1.0] where 1.0 = short thinking (efficient), 0.0 = 10K+ chars.
    """
    return 1.0 - min(1.0, block_length / 10_000)


# --- S9 Delta: Multi-Mode Escalation ---

def escalate_critical(
    state_dir: Path,
    block_length: int,
    turn: int,
    session_id: str,
) -> list[str]:
    """When CRITICAL threshold crossed, alert Coach and IR modes.

    Queues advisory injections to both modes:
    - Coach: decomposition strategy suggestion
    - IR: generate alternative approaches

    Returns: list of injection descriptions queued.
    """
    escalations = []

    coach_text = (
        f"[SENTINEL:TRIPWIRE] Working session in critical thinking block "
        f"({block_length:,} chars at turn {turn}). "
        f"Consider intervening with a decomposition strategy."
    )
    ir_text = (
        f"[SENTINEL:TRIPWIRE] Working session struggling "
        f"({block_length:,} chars at turn {turn}). "
        f"Generate 2-3 alternative approaches for the current task."
    )

    # Queue via file-based injection (avoids circular import with daemon_injection)
    import json
    escalation_dir = state_dir / "tripwire_escalations"
    escalation_dir.mkdir(parents=True, exist_ok=True)
    for mode, text in [("coach", coach_text), ("idea_reactor", ir_text)]:
        entry = {
            "mode": mode,
            "text": text,
            "turn": turn,
            "session_id": session_id,
            "block_length": block_length,
        }
        with (escalation_dir / f"{mode}_pending.jsonl").open("a") as f:
            f.write(json.dumps(entry) + "\n")
        escalations.append(f"{mode}: tripwire escalation queued")

    logger.info("Tripwire critical escalation: %d chars, queued to coach + IR", block_length)
    return escalations
