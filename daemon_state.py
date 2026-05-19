"""Daemon shared state -- project resolution, state managers, GRPO engines."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import config
from braintrust_forwarder import BraintrustForwarder
from grpo import SentinelGRPO
from models import Interaction
from neural_scorer import NeuralScorer
from state import StateManager

logger = logging.getLogger("sentinel")


class DaemonState:
    """Shared mutable state for all daemon handlers.

    Replaces the closure variables in create_app(). Each handler module
    receives a reference to one DaemonState instance.
    """

    def __init__(self, state_dir: Optional[Path] = None):
        self.registry: dict = config.load_registry()  # Routing needs all paths; S2 validation at subprocess boundary

        # Per-project infrastructure (lazily created)
        self.project_states: dict[str, StateManager] = {}
        self.project_grpos: dict[str, SentinelGRPO] = {}
        self.project_interactions: dict[str, dict[str, list[Interaction]]] = {}
        self.project_turn_counts: dict[str, int] = {}

        # Global fallback
        self.global_state = StateManager(state_dir=state_dir or config.STATE_DIR)
        self.scorer = NeuralScorer()
        self.global_grpo = SentinelGRPO(
            state_manager=self.global_state, neural_scorer=self.scorer
        )
        self.global_interactions: dict[str, list[Interaction]] = {}
        self.global_turn_count: int = 0

        # Braintrust forwarder (no-op when API key not set)
        self.braintrust = BraintrustForwarder()

    def get_or_create_project(
        self, project_path: str
    ) -> tuple[StateManager, SentinelGRPO, dict, str]:
        """Get or lazily create per-project state infrastructure."""
        if project_path not in self.project_states:
            pdir = config.project_state_dir(project_path)
            sm = StateManager(state_dir=pdir)
            self.project_states[project_path] = sm
            self.project_grpos[project_path] = SentinelGRPO(
                state_manager=sm, neural_scorer=self.scorer
            )
            self.project_interactions[project_path] = {}
            self.project_turn_counts[project_path] = 0
        pid = config.project_id(project_path)
        return (
            self.project_states[project_path],
            self.project_grpos[project_path],
            self.project_interactions[project_path],
            pid,
        )

    def resolve_project(
        self, cwd: str
    ) -> tuple[StateManager, SentinelGRPO, dict, str, bool]:
        """Resolve cwd to a project.

        Returns (state, grpo, interactions, project_id, is_project).
        """
        project_path = config.match_project(cwd, self.registry)
        if project_path:
            state, grpo, interactions, pid = self.get_or_create_project(project_path)
            return state, grpo, interactions, pid, True
        return (
            self.global_state,
            self.global_grpo,
            self.global_interactions,
            "global",
            False,
        )

    def resolve_project_by_session(self, session_id: str):
        """Resolve a project state from session_id (for thinking_capture which has no cwd)."""
        for path in self.registry:
            state, _grpo, interactions, _pid = self.get_or_create_project(path)
            if session_id in interactions:
                return state
        # Fallback: use first registered project or global
        if self.registry:
            return self.get_or_create_project(next(iter(self.registry)))[0]
        return self.global_state

    def resolve_project_by_pid(self, pid: str) -> StateManager:
        """Resolve a cached project StateManager from a canonical project id."""
        pid = config.validate_pid(pid)
        if pid == "global":
            return self.global_state
        for path in self.registry:
            if config.project_id(path) == pid:
                return self.get_or_create_project(path)[0]
        logger.warning("resolve_project_by_pid: no match for %r, using global state", pid)
        return self.global_state

    def resolve_state_for_query(self, project: str = "") -> StateManager:
        """Resolve a state manager from a project query param."""
        if project:
            matched = config.match_project(project, self.registry)
            if matched:
                return self.get_or_create_project(matched)[0]
            for path in self.registry:
                if config.project_id(path) == project:
                    return self.get_or_create_project(path)[0]
            # No match — log warning, fall through to global (don't silently pick arbitrary project)
            logger.warning(f"resolve_state_for_query: no match for '{project}', using global state")
        if self.registry and not project:
            # Only use first project when NO project was specified (backward compat for single-project setups)
            return self.get_or_create_project(next(iter(self.registry)))[0]
        return self.global_state

    def is_path_in_project(self, file_path: str) -> bool:
        """R3: Validate file_path is within a registered project directory."""
        if not file_path:
            return False
        try:
            resolved = str(Path(file_path).resolve())
        except (OSError, ValueError):
            return False
        for project_path in self.registry:
            if resolved.startswith(project_path):
                return True
        return False
