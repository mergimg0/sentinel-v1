"""Knowledge Asymmetry Bridge -- proactive knowledge gap detection.

Detects information asymmetries between user, system memory, and codebase.
Surfaces relevant knowledge at natural breakpoints (between tasks, after errors).

Rules:
    - ONE sentence max per bridge injection
    - NEVER inject if user is in flow (edit_density > 2/turn)
    - ONLY inject at natural breakpoints

Cross-layer integration: runs alongside all 5 VCS layers.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

logger = logging.getLogger("sentinel.knowledge_bridge")


class AsymmetryType(BaseModel):
    """A detected knowledge asymmetry."""
    source: str = ""           # "system_memory" | "project_memory" | "code_state"
    knowledge: str = ""        # The knowledge the user likely doesn't have
    relevance_score: float = 0.0
    reason: str = ""           # Why this is relevant right now
    injection_text: str = ""   # ONE sentence max


class BridgeState(BaseModel):
    """Tracks bridge state per session."""
    session_id: str = ""
    asymmetries_surfaced: int = 0
    last_injection_turn: int = 0
    user_is_in_flow: bool = False
    recent_edit_density: float = 0.0


class KnowledgeAsymmetryBridge:
    """Continuous knowledge gap detector."""

    # Minimum turns between bridge injections
    MIN_INJECTION_GAP = 5
    # Edit density threshold for flow detection
    FLOW_THRESHOLD = 0.4
    # Minimum relevance to surface
    MIN_RELEVANCE = 0.7

    def __init__(self, state_dir: Path):
        self._state_dir = state_dir
        self._sessions: dict[str, BridgeState] = {}
        self._memory_cache: list[dict] = []
        self._last_cache_refresh: float = 0

    def check_asymmetry(
        self,
        session_id: str,
        current_turn: int,
        user_action: str,
        edit_density: float,
        recent_files: list[str],
        system_memories: Optional[list[dict]] = None,
        project_memories: Optional[list[dict]] = None,
    ) -> Optional[AsymmetryType]:
        """Check for knowledge asymmetries on the current turn.

        Returns an AsymmetryType if a gap is detected and conditions allow injection.
        Returns None if user is in flow, too soon since last injection, or no gap found.
        """
        state = self._sessions.setdefault(session_id, BridgeState(session_id=session_id))
        state.recent_edit_density = edit_density

        # Flow detection: don't interrupt productive writing
        if edit_density > self.FLOW_THRESHOLD:
            state.user_is_in_flow = True
            return None
        state.user_is_in_flow = False

        # Injection gap: don't inject too frequently
        if current_turn - state.last_injection_turn < self.MIN_INJECTION_GAP:
            return None

        # Search system memories for relevant knowledge
        memories = (system_memories or []) + (project_memories or [])
        if not memories:
            return None

        best_asymmetry = None
        best_score = 0.0

        action_words = set(user_action.lower().split())
        file_basenames = {f.rsplit("/", 1)[-1].lower() if "/" in f else f.lower() for f in recent_files}

        for memory in memories:
            content = memory.get("content", "").lower()
            tags = memory.get("tags", [])

            # Compute relevance via keyword overlap
            memory_words = set(content.split())
            word_overlap = len(action_words & memory_words)
            file_overlap = sum(1 for fb in file_basenames if fb in content)

            relevance = 0.0
            if word_overlap >= 3:
                relevance += 0.3 * min(word_overlap / 5, 1.0)
            if file_overlap >= 1:
                relevance += 0.4
            if any(t.lower() in user_action.lower() for t in tags):
                relevance += 0.3

            if relevance > best_score and relevance >= self.MIN_RELEVANCE:
                # Check if user has likely already seen this
                if not self._user_likely_knows(user_action, content):
                    best_score = relevance
                    best_asymmetry = AsymmetryType(
                        source=memory.get("source", "system_memory"),
                        knowledge=content[:200],
                        relevance_score=relevance,
                        reason=f"Relevant to {', '.join(list(file_basenames)[:3])}",
                        injection_text=self._format_bridge(content, memory.get("source", "")),
                    )

        if best_asymmetry:
            state.last_injection_turn = current_turn
            state.asymmetries_surfaced += 1
            logger.info("Bridge asymmetry surfaced: score=%.2f source=%s",
                        best_asymmetry.relevance_score, best_asymmetry.source)

        return best_asymmetry

    @staticmethod
    def _user_likely_knows(user_action: str, knowledge: str) -> bool:
        """Check if the user's action already demonstrates awareness of this knowledge."""
        # If user's text contains key phrases from the knowledge, they already know
        knowledge_key_phrases = [w for w in knowledge.split() if len(w) > 5][:5]
        if not knowledge_key_phrases:
            return False
        matches = sum(1 for phrase in knowledge_key_phrases if phrase in user_action.lower())
        return matches >= 3

    @staticmethod
    def _format_bridge(knowledge: str, source: str) -> str:
        """Format a ONE sentence bridge injection."""
        # Extract first meaningful sentence
        sentences = knowledge.split(".")
        first = sentences[0].strip() if sentences else knowledge[:100]
        if len(first) > 120:
            first = first[:117] + "..."
        source_label = source.replace("_", " ") if source else "memory"
        return f"[BRIDGE] From {source_label}: {first}."

    def get_session_stats(self, session_id: str) -> dict:
        state = self._sessions.get(session_id)
        if not state:
            return {"asymmetries_surfaced": 0}
        return {
            "asymmetries_surfaced": state.asymmetries_surfaced,
            "user_in_flow": state.user_is_in_flow,
            "last_injection_turn": state.last_injection_turn,
        }


# --- Module-level API ---

_bridges: dict[str, KnowledgeAsymmetryBridge] = {}


def get_bridge(state_dir: Path) -> KnowledgeAsymmetryBridge:
    key = str(state_dir)
    if key not in _bridges:
        _bridges[key] = KnowledgeAsymmetryBridge(state_dir)
    return _bridges[key]
