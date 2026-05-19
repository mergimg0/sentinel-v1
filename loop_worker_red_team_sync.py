"""Best-effort in-process sync of Loop Worker missions to Red Team's
goal-context store. Per SPEC_LOOP_WORKER_MODE.md §6 Phase 4 (D4/D5).

Why in-process: Red Team is registered into the same FastAPI app and shares
the daemon process. HTTP self-loopback would re-traverse the bearer-token
middleware just to call our own handler — adds latency and a failure mode.
The handlers in daemon_red_team_api.py are closures over `ds` so we can't
call them directly; instead, we mirror their goal-context creation logic
in-process using the module-level _gate / _registry singletons.

Failure semantics (Q2 → option (b) per spec §10):
  - Red Team uninitialized → return (None, "red_team_not_initialized: <err>")
  - Goal too vague → return (None, "vague: <reason>")
  - Success → return (goal_id, None)

Caller (declare_mission / update_mission handler) surfaces the warning in
the response under `red_team_sync_warning`. The mission decl/update still
succeeds locally regardless.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger("sentinel.loop_worker.red_team_sync")


def _build_goal_text(objective: str, acceptance_criteria: list[str]) -> str:
    """Compose the Red Team goal_text per spec §6 Phase 4.declare_mission."""
    text = objective
    if acceptance_criteria:
        text += " | Acceptance: " + "; ".join(acceptance_criteria[:3])
    return text


async def declare_to_red_team(
    pid: str,
    objective: str,
    acceptance_criteria: list[str],
) -> tuple[Optional[str], Optional[str]]:
    """Create or refresh a Red Team goal_context for this Loop Worker mission.

    Returns (goal_id, warning). On success, goal_id is set and warning is None.
    """
    try:
        from daemon_red_team_api import _is_acceptable_goal  # noqa: E402
        import daemon_red_team_api  # noqa: E402
        from red_team_session import GoalContext  # noqa: E402
    except Exception as exc:  # pragma: no cover — import-time defense
        return None, f"red_team_not_initialized: import_error={exc}"

    gate = getattr(daemon_red_team_api, "_gate", None)
    registry = getattr(daemon_red_team_api, "_registry", None)
    if gate is None or registry is None:
        return None, "red_team_not_initialized: gate or registry is None"

    goal_text = _build_goal_text(objective, acceptance_criteria).strip()
    ok, reason = _is_acceptable_goal(goal_text)
    if not ok:
        return None, f"vague: {reason}"

    session_id = f"loop_worker_mission:{pid}"
    try:
        session = await registry.get_or_create(session_id, pid, "in_project")
    except Exception as exc:
        logger.warning("loop_worker red_team get_or_create failed: %s", exc, exc_info=True)
        return None, f"red_team_not_initialized: registry_error={exc}"

    async with session._lock:
        now = datetime.now(timezone.utc)
        existing = session.goal_context
        new_goal_id = uuid.uuid4().hex
        session.goal_context = GoalContext(
            text=goal_text,
            goal_id=new_goal_id,
            declared_at=existing.declared_at if existing else now,
            last_updated=now,
            proposal_chain=list(existing.proposal_chain) if existing else [],
        )
    return session.goal_context.goal_id, None


async def update_in_red_team(
    pid: str,
    objective: str,
    acceptance_criteria: list[str],
) -> tuple[Optional[str], Optional[str]]:
    """Mirror /red_team/update_goal: rotate goal_id on free-form update.

    Equivalent to declare_to_red_team — both mutate goal_context with a fresh
    goal_id. Loop Worker uses the same session_id in both cases so the
    Red Team session is reused, not re-created.
    """
    return await declare_to_red_team(pid, objective, acceptance_criteria)
