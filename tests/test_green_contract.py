"""Tests for the Green Contract — graduated injection quality."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from green_contract import GreenLevel, assess_green_level, green_priority_multiplier


def test_proposed_level():
    inj = {"mode": "prompt_forge", "confidence": 0.3}
    level = assess_green_level(inj, set(), set())
    assert level == GreenLevel.PROPOSED


def test_confidence_level():
    inj = {"mode": "prompt_forge", "confidence": 0.85}
    level = assess_green_level(inj, set(), set())
    assert level == GreenLevel.CONFIDENCE


def test_cross_mode_level():
    inj = {"mode": "prompt_forge", "confidence": 0.85,
           "parent_id": "p1", "origin_mode": "idea_reactor"}
    level = assess_green_level(inj, set(), set())
    assert level == GreenLevel.CROSS_MODE


def test_adopted_level():
    inj = {"insight_id": "i1", "mode": "prompt_forge", "confidence": 0.5}
    level = assess_green_level(inj, set(), {"i1"})
    assert level == GreenLevel.ADOPTED


def test_graduated_level():
    inj = {"insight_id": "i1", "mode": "prompt_forge", "confidence": 0.5}
    level = assess_green_level(inj, {"i1"}, set())
    assert level == GreenLevel.GRADUATED


def test_graduated_beats_adopted():
    """GRADUATED should take priority over ADOPTED."""
    inj = {"insight_id": "i1", "mode": "prompt_forge", "confidence": 0.9}
    level = assess_green_level(inj, {"i1"}, {"i1"})
    assert level == GreenLevel.GRADUATED


def test_priority_multipliers():
    assert green_priority_multiplier(GreenLevel.PROPOSED) == 1.0
    assert green_priority_multiplier(GreenLevel.CONFIDENCE) == 1.2
    assert green_priority_multiplier(GreenLevel.CROSS_MODE) == 1.5
    assert green_priority_multiplier(GreenLevel.ADOPTED) == 1.8
    assert green_priority_multiplier(GreenLevel.GRADUATED) == 0.5


def test_graduated_lower_than_adopted():
    """GRADUATED has lower priority than ADOPTED (already in context lib)."""
    assert green_priority_multiplier(GreenLevel.GRADUATED) < green_priority_multiplier(GreenLevel.ADOPTED)


def test_mode_specific_thresholds():
    """Orange team needs higher confidence (0.85) than idea reactor (0.65)."""
    ot_inj = {"mode": "orange_team", "confidence": 0.80}
    ir_inj = {"mode": "idea_reactor", "confidence": 0.65}
    assert assess_green_level(ot_inj, set(), set()) == GreenLevel.PROPOSED
    assert assess_green_level(ir_inj, set(), set()) == GreenLevel.CONFIDENCE


def test_level_ordering():
    assert GreenLevel.PROPOSED < GreenLevel.CONFIDENCE
    assert GreenLevel.CONFIDENCE < GreenLevel.CROSS_MODE
    assert GreenLevel.CROSS_MODE < GreenLevel.ADOPTED
    assert GreenLevel.ADOPTED < GreenLevel.GRADUATED
