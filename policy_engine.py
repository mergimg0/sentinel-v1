"""Policy Rule Engine -- composable injection decision rules.

Models CC's PolicyEngine with And/Or conditions and typed actions.
Each rule has a condition tree and an action (allow, deny, defer, boost).

Replaces the hardcoded if/else chains in daemon_injection.py with
composable, testable, auditable policy rules.

Example:
    engine = PolicyEngine(default_injection_policies())
    for candidate in candidates:
        if engine.should_deny(candidate, ctx):
            candidates.remove(candidate)
        else:
            candidate["priority"] *= engine.compute_boost(candidate, ctx)
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

logger = logging.getLogger("sentinel.policy")


class PolicyAction(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    DEFER = "defer"
    BOOST = "boost"
    DAMPEN = "dampen"


@dataclass
class PolicyResult:
    """Result of evaluating a policy rule against a candidate."""
    rule_name: str
    action: PolicyAction
    matched: bool
    boost_factor: float = 1.0
    reason: str = ""


@dataclass
class EvalContext:
    """Context passed to conditions for evaluation.

    Populated once per turn from daemon state, then reused
    for all candidates.
    """
    turn: int = 0
    session_id: str = ""
    recent_dismissals: dict[str, int] = field(default_factory=dict)
    recent_categories: dict[str, int] = field(default_factory=dict)
    session_phase: str = "orientation"
    turn_theme: str = "mixed"
    is_exploration_turn: bool = False
    files_touched: set = field(default_factory=set)
    convergence_gap: float = 1.0
    is_cold_start: bool = False


# --- Conditions (composable) ---

class Condition(ABC):
    @abstractmethod
    def evaluate(self, candidate: dict, ctx: EvalContext) -> bool:
        pass


class And(Condition):
    def __init__(self, *conditions: Condition):
        self.conditions = conditions

    def evaluate(self, candidate: dict, ctx: EvalContext) -> bool:
        return all(c.evaluate(candidate, ctx) for c in self.conditions)


class Or(Condition):
    def __init__(self, *conditions: Condition):
        self.conditions = conditions

    def evaluate(self, candidate: dict, ctx: EvalContext) -> bool:
        return any(c.evaluate(candidate, ctx) for c in self.conditions)


class Not(Condition):
    def __init__(self, condition: Condition):
        self.condition = condition

    def evaluate(self, candidate: dict, ctx: EvalContext) -> bool:
        return not self.condition.evaluate(candidate, ctx)


class Always(Condition):
    def evaluate(self, candidate: dict, ctx: EvalContext) -> bool:
        return True


# --- Domain-specific conditions ---

class ModeRecentlyDismissed(Condition):
    """True if the candidate's mode was dismissed within the window."""
    def __init__(self, window: int = 5):
        self.window = window

    def evaluate(self, candidate: dict, ctx: EvalContext) -> bool:
        mode = candidate.get("mode", "")
        last_dismissed = ctx.recent_dismissals.get(mode)
        if last_dismissed is None:
            return False
        return (ctx.turn - last_dismissed) < self.window


class CategoryRecentlyDelivered(Condition):
    """True if this candidate's category was delivered recently."""
    def __init__(self, min_gap: int = 2):
        self.min_gap = min_gap

    def evaluate(self, candidate: dict, ctx: EvalContext) -> bool:
        try:
            from meta_grpo import extract_injection_category
            cat = extract_injection_category(candidate.get("text", ""), {})
        except ImportError:
            return False
        if not cat:
            return False
        last_delivered = ctx.recent_categories.get(cat)
        if last_delivered is None:
            return False
        return (ctx.turn - last_delivered) < self.min_gap


class ThemeMatch(Condition):
    """True if the candidate's mode matches the turn theme."""
    def evaluate(self, candidate: dict, ctx: EvalContext) -> bool:
        return ctx.turn_theme != "mixed" and candidate.get("mode") == ctx.turn_theme


class PhaseAffinity(Condition):
    """True if the candidate's mode has affinity with the session phase."""
    AFFINITIES = {
        "orientation": {"arch_sentinel", "insight_miner"},
        "planning": {"idea_reactor", "arch_sentinel"},
        "implementation": {"prompt_forge", "idea_reactor"},
        "verification": {"orange_team", "arch_sentinel", "token_economist"},
        "commit": {"orange_team", "token_economist"},
    }

    def evaluate(self, candidate: dict, ctx: EvalContext) -> bool:
        affine_modes = self.AFFINITIES.get(ctx.session_phase, set())
        return candidate.get("mode", "") in affine_modes


class ConfidenceAbove(Condition):
    """True if the candidate's confidence exceeds a threshold."""
    def __init__(self, threshold: float):
        self.threshold = threshold

    def evaluate(self, candidate: dict, ctx: EvalContext) -> bool:
        return candidate.get("confidence", 0) >= self.threshold


class IsCurated(Condition):
    """True if the candidate was curated (not auto-generated)."""
    def evaluate(self, candidate: dict, ctx: EvalContext) -> bool:
        return candidate.get("curated", False)


class MentionsModifiedFile(Condition):
    """True if the candidate text mentions a file that was already modified."""
    def evaluate(self, candidate: dict, ctx: EvalContext) -> bool:
        text = candidate.get("text", "")
        for f in ctx.files_touched:
            basename = f.rsplit("/", 1)[-1] if "/" in f else f
            if basename and len(basename) > 3 and basename in text:
                return True
        return False


class IsExplorationTurn(Condition):
    """True if this is an exploration turn (uniform weights)."""
    def evaluate(self, candidate: dict, ctx: EvalContext) -> bool:
        return ctx.is_exploration_turn


class ColdStart(Condition):
    """True during cold start (early session, high convergence gap)."""
    def evaluate(self, candidate: dict, ctx: EvalContext) -> bool:
        return ctx.is_cold_start


# --- Policy Rule ---

@dataclass
class PolicyRule:
    name: str
    condition: Condition
    action: PolicyAction
    boost_factor: float = 1.0
    dampen_factor: float = 1.0
    reason: str = ""


# --- Policy Engine ---

class PolicyEngine:
    """Evaluates candidates against a list of policy rules.

    Rules are evaluated in order. First matching rule wins for
    DENY/DEFER actions. BOOST/DAMPEN are accumulated.
    """

    def __init__(self, rules: list[PolicyRule]):
        self.rules = rules

    def evaluate(self, candidate: dict, ctx: EvalContext) -> list[PolicyResult]:
        results = []
        for rule in self.rules:
            matched = rule.condition.evaluate(candidate, ctx)
            results.append(PolicyResult(
                rule_name=rule.name,
                action=rule.action if matched else PolicyAction.ALLOW,
                matched=matched,
                boost_factor=rule.boost_factor if matched else 1.0,
                reason=rule.reason if matched else "",
            ))
        return results

    def should_deny(self, candidate: dict, ctx: EvalContext) -> Optional[str]:
        """Quick check: should this candidate be denied? Returns reason or None."""
        for rule in self.rules:
            if rule.action == PolicyAction.DENY and rule.condition.evaluate(candidate, ctx):
                return rule.reason or rule.name
        return None

    def compute_boost(self, candidate: dict, ctx: EvalContext) -> float:
        """Compute cumulative boost/dampen factor for a candidate."""
        factor = 1.0
        for rule in self.rules:
            if not rule.condition.evaluate(candidate, ctx):
                continue
            if rule.action == PolicyAction.BOOST:
                factor *= rule.boost_factor
            elif rule.action == PolicyAction.DAMPEN:
                factor *= rule.dampen_factor
        return factor


# --- Default Policy Set ---

def default_injection_policies() -> list[PolicyRule]:
    """Build the default injection policy set.

    Each rule corresponds to a hardcoded block in daemon_injection.py.
    """
    return [
        PolicyRule(
            name="dismissal_cooldown",
            condition=ModeRecentlyDismissed(window=5),
            action=PolicyAction.DENY,
            reason="Mode was recently dismissed",
        ),
        PolicyRule(
            name="category_gap",
            condition=CategoryRecentlyDelivered(min_gap=2),
            action=PolicyAction.DENY,
            reason="Same category delivered recently",
        ),
        PolicyRule(
            name="stale_file_filter",
            condition=And(IsCurated(), MentionsModifiedFile()),
            action=PolicyAction.DENY,
            reason="References already-modified file",
        ),
        PolicyRule(
            name="theme_boost",
            condition=ThemeMatch(),
            action=PolicyAction.BOOST,
            boost_factor=1.5,
        ),
        PolicyRule(
            name="theme_dampen",
            condition=And(Not(ThemeMatch()), Not(IsExplorationTurn())),
            action=PolicyAction.DAMPEN,
            dampen_factor=0.7,
        ),
        PolicyRule(
            name="phase_affinity_boost",
            condition=PhaseAffinity(),
            action=PolicyAction.BOOST,
            boost_factor=1.3,
        ),
        PolicyRule(
            name="cold_start_gate",
            condition=And(ColdStart(), Not(ConfidenceAbove(0.95))),
            action=PolicyAction.DENY,
            reason="Below cold-start confidence threshold",
        ),
    ]
