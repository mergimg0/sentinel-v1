"""Tests for the Policy Rule Engine."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from policy_engine import (
    PolicyEngine, PolicyAction, PolicyRule, EvalContext,
    And, Or, Not, Always,
    ModeRecentlyDismissed, ThemeMatch, PhaseAffinity,
    ConfidenceAbove, IsExplorationTurn, ColdStart,
    default_injection_policies,
)


def test_always_condition():
    ctx = EvalContext()
    assert Always().evaluate({}, ctx)


def test_not_condition():
    ctx = EvalContext()
    assert Not(Always()).evaluate({}, ctx) is False


def test_and_condition():
    ctx = EvalContext()
    assert And(Always(), Always()).evaluate({}, ctx)
    assert And(Always(), Not(Always())).evaluate({}, ctx) is False


def test_or_condition():
    ctx = EvalContext()
    assert Or(Always(), Not(Always())).evaluate({}, ctx)
    assert Or(Not(Always()), Not(Always())).evaluate({}, ctx) is False


def test_mode_recently_dismissed():
    ctx = EvalContext(turn=10, recent_dismissals={"orange_team": 7})
    cond = ModeRecentlyDismissed(window=5)
    assert cond.evaluate({"mode": "orange_team"}, ctx)  # 10-7=3 < 5
    assert not cond.evaluate({"mode": "prompt_forge"}, ctx)  # Not dismissed


def test_theme_match():
    ctx = EvalContext(turn_theme="orange_team")
    assert ThemeMatch().evaluate({"mode": "orange_team"}, ctx)
    assert not ThemeMatch().evaluate({"mode": "prompt_forge"}, ctx)


def test_theme_match_mixed():
    ctx = EvalContext(turn_theme="mixed")
    assert not ThemeMatch().evaluate({"mode": "orange_team"}, ctx)


def test_phase_affinity():
    ctx = EvalContext(session_phase="verification")
    assert PhaseAffinity().evaluate({"mode": "orange_team"}, ctx)
    assert not PhaseAffinity().evaluate({"mode": "idea_reactor"}, ctx)


def test_confidence_above():
    ctx = EvalContext()
    assert ConfidenceAbove(0.8).evaluate({"confidence": 0.9}, ctx)
    assert not ConfidenceAbove(0.8).evaluate({"confidence": 0.5}, ctx)


def test_cold_start():
    assert ColdStart().evaluate({}, EvalContext(is_cold_start=True))
    assert not ColdStart().evaluate({}, EvalContext(is_cold_start=False))


def test_exploration_turn():
    assert IsExplorationTurn().evaluate({}, EvalContext(is_exploration_turn=True))
    assert not IsExplorationTurn().evaluate({}, EvalContext(is_exploration_turn=False))


def test_engine_should_deny():
    rules = [
        PolicyRule(name="block_low", condition=Not(ConfidenceAbove(0.5)),
                   action=PolicyAction.DENY, reason="Too low"),
    ]
    engine = PolicyEngine(rules)
    assert engine.should_deny({"confidence": 0.3}, EvalContext()) == "Too low"
    assert engine.should_deny({"confidence": 0.8}, EvalContext()) is None


def test_engine_compute_boost():
    rules = [
        PolicyRule(name="b1", condition=Always(), action=PolicyAction.BOOST, boost_factor=1.5),
        PolicyRule(name="b2", condition=Always(), action=PolicyAction.BOOST, boost_factor=1.2),
    ]
    engine = PolicyEngine(rules)
    factor = engine.compute_boost({}, EvalContext())
    assert abs(factor - 1.8) < 0.01  # 1.5 * 1.2 = 1.8


def test_engine_dampen():
    rules = [
        PolicyRule(name="d1", condition=Always(), action=PolicyAction.DAMPEN, dampen_factor=0.7),
    ]
    engine = PolicyEngine(rules)
    assert abs(engine.compute_boost({}, EvalContext()) - 0.7) < 0.01


def test_default_policies_build():
    policies = default_injection_policies()
    assert len(policies) == 7
    names = [p.name for p in policies]
    assert "dismissal_cooldown" in names
    assert "category_gap" in names
    assert "cold_start_gate" in names


def test_default_policy_cold_start_denies_low_confidence():
    engine = PolicyEngine(default_injection_policies())
    ctx = EvalContext(is_cold_start=True)
    reason = engine.should_deny({"confidence": 0.8, "mode": "prompt_forge"}, ctx)
    assert reason is not None  # Below 0.95 during cold start


def test_default_policy_allows_high_confidence_cold_start():
    engine = PolicyEngine(default_injection_policies())
    ctx = EvalContext(is_cold_start=True)
    candidate = {"confidence": 0.96, "mode": "prompt_forge"}
    # cold_start_gate: And(ColdStart(), Not(ConfidenceAbove(0.95)))
    # 0.96 >= 0.95, so Not(ConfidenceAbove(0.95)) = False, so And = False
    # The cold_start_gate should NOT match
    results = engine.evaluate(candidate, ctx)
    cold_gate = [r for r in results if r.rule_name == "cold_start_gate"]
    assert cold_gate[0].matched is False
