"""Stress tests for daemon_injection.py god module (856 lines).

6 adversarial stress tests targeting:
  1. Priority multiplier stacking explosion
  2. Biodiversity reserve displacing critical security injection
  3. Noise budget collapse under triple constraint
  4. Cooperative clustering union-find edge cases
  5. Relevance decay with extreme timestamps
  6. Compact summary truncation under character budget

pf-ot-010-godmod-stress
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

pytestmark = pytest.mark.slow

import config
from models import SOSState, Interaction
from daemon_injection import (
    _compute_injection_relevance,
    _compact_summary,
    _cluster_cooperatives,
    _confidence_stage,
    _detect_turn_theme,
    _detect_session_phase,
    _injection_type_multiplier,
    select_and_deliver,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_state(tmp_path, turn=10, files_touched=None):
    """Create a minimal mock state that satisfies select_and_deliver."""
    state = MagicMock()
    state.state_dir = tmp_path
    state._turn_count = turn
    state._files_touched = files_touched or []
    state._last_session_phase = "implementation"

    sos = SOSState(
        mode="prompt_forge",
        weights={"security": 0.2, "edge_cases": 0.2, "scalability": 0.15,
                 "intent_drift": 0.2, "pattern_violations": 0.15, "error_handling": 0.1},
        orbit=[0.55, 0.56, 0.57],
        iteration=3,
        convergence_gap=0.43,
        category_breadth={"security": 0.9, "edge_cases": 0.5, "scalability": 0.2},
    )
    state.load_sos.return_value = sos

    state.read_pending_injections.return_value = []
    state.rewrite_pending_injections.return_value = None
    state.read_context.return_value = {
        "recent_tools": [{"tool": "Edit", "file": "/a.py", "turn": turn}],
        "recent_prompts": [{"summary": "implement the feature", "ts": "2026-04-04T17:00:00Z"}],
    }
    return state


def _make_interactions(sid, turns=None):
    """Create interaction dict for a session."""
    interactions = {}
    if turns:
        interactions[sid] = [
            Interaction(turn=t, response_quality=0.7) for t in turns
        ]
    else:
        interactions[sid] = []
    return interactions


def _noop_log(*args, **kwargs):
    pass


def _make_pending_injection(text, mode="orange_team", confidence=0.92,
                            insight_id="test-inj", queued_at=None):
    return {
        "injectable_text": text,
        "mode": mode,
        "confidence": confidence,
        "insight_id": insight_id,
        "queued_at": queued_at or datetime.now(timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# STRESS TEST 1: Priority multiplier stacking explosion
#
# A candidate matching ALL positive multipliers accumulates:
#   curated(1.2) x theme(1.5) x phase(1.4) x size(1.2) x breadth_learned(1.1)
#   = ~3.3x boost
# This can cause a low-confidence injection to outrank a critical high-conf one.
# ---------------------------------------------------------------------------

class TestPriorityMultiplierStacking:
    """Verify that multiplicative priority boosts don't allow low-confidence
    injections to eclipse high-confidence critical ones."""

    def test_low_conf_cannot_outrank_high_conf_critical(self, tmp_path):
        state = _make_state(tmp_path, turn=10)
        # Set phase to "verification" (gives orange_team 1.4x)
        state.read_context.return_value = {
            "recent_tools": [
                {"tool": "Bash", "file": "", "turn": t}
                for t in range(6, 11)
            ],
            "recent_prompts": [{"summary": "run tests and verify", "ts": "now"}],
        }

        # Low-confidence injection that matches every positive multiplier:
        # curated, short text (<500 chars), theme match, phase match
        low_conf = _make_pending_injection(
            "[SENTINEL:ORANGE_TEAM] Minor style suggestion",
            mode="orange_team", confidence=0.50,
        )
        # High-confidence critical security finding, different mode
        high_conf = _make_pending_injection(
            "[SENTINEL:PROMPT_FORGE] Critical vulnerability in user input handler at "
            "api/routes.py:42. User-controlled string used directly in query. "
            "P0 security issue requiring immediate fix before deployment. " * 3,
            mode="prompt_forge", confidence=0.95,
            insight_id="critical-sec",
        )
        state.read_pending_injections.return_value = [low_conf, high_conf]

        sid = "sess-1"
        interactions = _make_interactions(sid, turns=[1, 2, 3, 4, 5, 6, 7, 8, 9])

        with patch("daemon_injection.MetaGRPO") as MockMeta:
            meta_inst = MockMeta.return_value
            meta_inst.load_meta_weights.return_value = {
                m: 1.0 / len(config.MODES) for m in config.MODES
            }
            meta_inst.detect_interference.return_value = []

            selected, text = select_and_deliver(
                state, interactions, sid, "proj-1", "run tests and verify",
                auto_result=None, stuck_result=None,
                event_log=tmp_path / "events.jsonl",
                from_mode=False, log_event_fn=_noop_log,
            )

        # The critical 0.95-confidence injection MUST be in position 0
        assert len(selected) >= 1
        conf_values = [c["confidence"] for c in selected]
        assert conf_values[0] >= 0.90, (
            f"Critical injection not in top slot; got confs={conf_values}"
        )

    def test_stacking_multiplier_ceiling(self, tmp_path):
        """Priority after all multipliers should never exceed 5x the base bid."""
        state = _make_state(tmp_path, turn=14)  # exploration turn (14 % 7 == 0)
        state.read_context.return_value = {
            "recent_tools": [
                {"tool": "Bash", "file": "", "turn": 14}
            ] * 6,
            "recent_prompts": [{"summary": "check security vulnerabilities", "ts": "now"}],
        }

        inj = _make_pending_injection(
            "[SENTINEL:ORANGE_TEAM] Short note",  # <500 chars = 1.2x size bonus
            mode="orange_team", confidence=0.95,
        )
        state.read_pending_injections.return_value = [inj]
        sid = "sess-1"
        interactions = _make_interactions(sid, turns=list(range(1, 14)))

        with patch("daemon_injection.MetaGRPO") as MockMeta:
            meta_inst = MockMeta.return_value
            meta_inst.load_meta_weights.return_value = {
                m: 1.0 / len(config.MODES) for m in config.MODES
            }
            meta_inst.detect_interference.return_value = []

            selected, _ = select_and_deliver(
                state, interactions, sid, "proj-1", "check security vulnerabilities",
                auto_result=None, stuck_result=None,
                event_log=tmp_path / "events.jsonl",
                from_mode=False, log_event_fn=_noop_log,
            )

        if selected:
            # Base bid ~ conf x meta_weight x rep x curated = 0.95 x 0.167 x 1.0 x 1.2 ~ 0.19
            # With all multipliers: should not exceed ~1.0 (5x base)
            assert selected[0]["priority"] < 1.0, (
                f"Priority exploded to {selected[0]['priority']}"
            )


# ---------------------------------------------------------------------------
# STRESS TEST 2: Biodiversity reserve displacing critical security injection
#
# Lines 757-781: When noise_budget >= 2, the biodiversity reserve displaces
# selected[-1] with a starved mode candidate. If a critical security injection
# lands in the last slot, it gets silently replaced.
# ---------------------------------------------------------------------------

class TestBiodiversityDisplacement:
    """Verify that biodiversity reserve cannot displace high-severity injections."""

    def test_starved_mode_displaces_last_selected(self, tmp_path):
        """Reproduce: 2 selected, critical OT at [-1], starved IR displaces it."""
        state = _make_state(tmp_path, turn=20)
        state.read_context.return_value = {
            "recent_tools": [{"tool": "Edit", "file": "/a.py", "turn": 20}],
            "recent_prompts": [{"summary": "implement feature", "ts": "now"}],
        }

        # Two curated injections: PF refactor + OT critical security finding
        pf_inj = _make_pending_injection(
            "[SENTINEL:PROMPT_FORGE] Refactor suggestion for utils.py",
            mode="prompt_forge", confidence=0.92, insight_id="pf-ref",
        )
        ot_critical = _make_pending_injection(
            "[SENTINEL:ORANGE_TEAM] Hardcoded secret in config — API key exposed",
            mode="orange_team", confidence=0.91, insight_id="ot-secret",
        )
        # Starved mode injection (low confidence) — idea_reactor hasn't been
        # delivered in 15+ turns
        ir_starved = _make_pending_injection(
            "[SENTINEL:IDEA_REACTOR] Have you considered using a monad?",
            mode="idea_reactor", confidence=0.60, insight_id="ir-monad",
        )
        state.read_pending_injections.return_value = [pf_inj, ot_critical, ir_starved]

        sid = "sess-1"
        # Build interactions where idea_reactor has no deliveries in last 15 turns
        inters = []
        for t in range(1, 20):
            inter = Interaction(turn=t, response_quality=0.7)
            # Only PF and OT get deliveries
            if t % 3 == 0:
                inter.injections_delivered = [{"mode": "prompt_forge", "text": "..."}]
            elif t % 3 == 1:
                inter.injections_delivered = [{"mode": "orange_team", "text": "..."}]
            inters.append(inter)
        interactions = {sid: inters}

        with patch("daemon_injection.MetaGRPO") as MockMeta:
            meta_inst = MockMeta.return_value
            meta_inst.load_meta_weights.return_value = {
                m: 1.0 / len(config.MODES) for m in config.MODES
            }
            meta_inst.detect_interference.return_value = []

            selected, _ = select_and_deliver(
                state, interactions, sid, "proj-1", "implement feature",
                auto_result=None, stuck_result=None,
                event_log=tmp_path / "events.jsonl",
                from_mode=False, log_event_fn=_noop_log,
            )

        # Record what modes were selected
        selected_ids = [c.get("insight_id", "") for c in selected]

        # If biodiversity reserve fired, idea_reactor displaced the last slot.
        # This test DOCUMENTS the behavior: starved IR should NOT displace
        # a high-confidence security finding.
        if "idea_reactor" in [c["mode"] for c in selected] and "ot-secret" not in selected_ids:
            pytest.fail(
                f"BIODIVERSITY BUG: Starved idea_reactor displaced critical OT "
                f"security finding. Selected IDs: {selected_ids}"
            )


# ---------------------------------------------------------------------------
# STRESS TEST 3: Noise budget collapse under triple constraint
#
# Line 751: noise_budget = min(pid_slots, curated+auto, cognitive_max)
# When cognitive_load >= 0.7: cognitive_max=1, metabolic="throttle": curated-1,
# PID signals low quality: pid_slots=1. All three force budget=1.
# Test that at least 1 injection survives and it's the highest priority.
# ---------------------------------------------------------------------------

class TestNoiseBudgetCollapse:
    """Verify behavior when all three budget layers constrain to minimum."""

    def test_triple_constraint_selects_highest_priority(self, tmp_path):
        state = _make_state(tmp_path, turn=10)
        # High cognitive load: many tools on this turn
        state.read_context.return_value = {
            "recent_tools": [
                {"tool": "Read", "file": f"/f{i}.py", "turn": 10}
                for i in range(10)  # 10 reads = high load
            ],
            "recent_prompts": [{"summary": "implement feature", "ts": "now"}],
        }

        # 4 candidates with different priorities
        candidates = []
        for i, (mode, conf) in enumerate([
            ("orange_team", 0.95),
            ("prompt_forge", 0.90),
            ("arch_sentinel", 0.85),
            ("idea_reactor", 0.80),
        ]):
            candidates.append(_make_pending_injection(
                f"[SENTINEL:{mode.upper()}] Finding #{i}",
                mode=mode, confidence=conf, insight_id=f"inj-{i}",
            ))
        state.read_pending_injections.return_value = candidates

        sid = "sess-1"
        interactions = _make_interactions(sid, turns=list(range(1, 10)))

        with patch("daemon_injection.MetaGRPO") as MockMeta:
            meta_inst = MockMeta.return_value
            meta_inst.load_meta_weights.return_value = {
                m: 1.0 / len(config.MODES) for m in config.MODES
            }
            meta_inst.detect_interference.return_value = []

            selected, text = select_and_deliver(
                state, interactions, sid, "proj-1", "implement feature",
                auto_result=None, stuck_result=None,
                event_log=tmp_path / "events.jsonl",
                from_mode=False, log_event_fn=_noop_log,
            )

        # Under high cognitive load, budget may collapse to 1-2
        # But at least 1 must survive (line 752: max(1, noise_budget))
        assert len(selected) >= 1, "Budget collapsed to zero — violates floor guarantee"
        # The survivor should be the highest-confidence candidate
        assert selected[0]["confidence"] >= 0.90, (
            f"Highest-priority candidate not selected under budget collapse; "
            f"got conf={selected[0]['confidence']}"
        )

    def test_budget_floor_guarantees_one(self, tmp_path):
        """Even with all constraints at minimum, at least 1 injection delivered."""
        state = _make_state(tmp_path, turn=10)
        state.read_context.return_value = {
            "recent_tools": [
                {"tool": "Read", "file": f"/f{i}.py", "turn": 10}
                for i in range(15)  # extreme load
            ],
            "recent_prompts": [{"summary": "debug", "ts": "now"}],
        }
        state.read_pending_injections.return_value = [
            _make_pending_injection(
                "[SENTINEL:ORANGE_TEAM] Critical P0 finding",
                mode="orange_team", confidence=0.95,
            ),
        ]

        sid = "sess-1"
        interactions = _make_interactions(sid, turns=list(range(1, 10)))

        with patch("daemon_injection.MetaGRPO") as MockMeta:
            meta_inst = MockMeta.return_value
            meta_inst.load_meta_weights.return_value = {
                m: 1.0 / len(config.MODES) for m in config.MODES
            }
            meta_inst.detect_interference.return_value = []

            selected, text = select_and_deliver(
                state, interactions, sid, "proj-1", "debug",
                auto_result=None, stuck_result=None,
                event_log=tmp_path / "events.jsonl",
                from_mode=False, log_event_fn=_noop_log,
            )

        assert len(selected) >= 1, "Floor guarantee violated — zero injections delivered"


# ---------------------------------------------------------------------------
# STRESS TEST 4: Cooperative clustering union-find edge cases
#
# _cluster_cooperatives (line 225-326) merges cooperative candidates.
# Edge cases: all-in-one-cluster, disconnected components, single-member.
# ---------------------------------------------------------------------------

class TestCooperativeClustering:
    """Test union-find correctness in _cluster_cooperatives."""

    def test_all_modes_cooperative_single_cluster(self):
        """When all candidates are pairwise cooperative, they form one compound."""
        candidates = [
            {"mode": "orange_team", "text": "[OT] finding", "confidence": 0.9, "priority": 0.5, "insight_id": "ot-1"},
            {"mode": "prompt_forge", "text": "[PF] finding", "confidence": 0.8, "priority": 0.4, "insight_id": "pf-1"},
            {"mode": "arch_sentinel", "text": "[AS] finding", "confidence": 0.7, "priority": 0.3, "insight_id": "as-1"},
        ]
        interference_results = [{
            "pairs": [
                {"modes": ["orange_team", "prompt_forge"], "cooperative": True},
                {"modes": ["prompt_forge", "arch_sentinel"], "cooperative": True},
                {"modes": ["orange_team", "arch_sentinel"], "cooperative": True},
            ]
        }]

        result = _cluster_cooperatives(candidates, interference_results, state_turn=10)

        compounds = [c for c in result if c.get("compound")]
        assert len(compounds) == 1, f"Expected 1 compound, got {len(compounds)}"
        assert len(compounds[0]["compound_members"]) == 3
        non_clustered = [c for c in result if not c.get("compound")]
        assert len(non_clustered) == 0

    def test_disconnected_components(self):
        """Two disconnected pairs produce two separate compounds."""
        candidates = [
            {"mode": "orange_team", "text": "[OT]", "confidence": 0.9, "priority": 0.5, "insight_id": "ot-1"},
            {"mode": "prompt_forge", "text": "[PF]", "confidence": 0.8, "priority": 0.4, "insight_id": "pf-1"},
            {"mode": "arch_sentinel", "text": "[AS]", "confidence": 0.7, "priority": 0.3, "insight_id": "as-1"},
            {"mode": "idea_reactor", "text": "[IR]", "confidence": 0.6, "priority": 0.2, "insight_id": "ir-1"},
        ]
        interference_results = [{
            "pairs": [
                {"modes": ["orange_team", "prompt_forge"], "cooperative": True},
                {"modes": ["arch_sentinel", "idea_reactor"], "cooperative": True},
            ]
        }]

        result = _cluster_cooperatives(candidates, interference_results, state_turn=10)

        compounds = [c for c in result if c.get("compound")]
        assert len(compounds) == 2, f"Expected 2 compounds, got {len(compounds)}"

    def test_single_member_cluster_not_compounded(self):
        """A cooperative edge where one mode has no candidate should not crash."""
        candidates = [
            {"mode": "orange_team", "text": "[OT]", "confidence": 0.9, "priority": 0.5, "insight_id": "ot-1"},
        ]
        interference_results = [{
            "pairs": [
                {"modes": ["orange_team", "ghost_mode"], "cooperative": True},
            ]
        }]

        result = _cluster_cooperatives(candidates, interference_results, state_turn=10)

        compounds = [c for c in result if c.get("compound")]
        assert len(compounds) == 0, "Ghost mode should not form a compound"

    def test_empty_interference(self):
        """No interference results: candidates returned unchanged."""
        candidates = [
            {"mode": "orange_team", "text": "[OT]", "confidence": 0.9, "priority": 0.5},
        ]
        result = _cluster_cooperatives(candidates, [], state_turn=10)
        assert result == candidates


# ---------------------------------------------------------------------------
# STRESS TEST 5: Relevance decay with extreme timestamps
#
# _compute_injection_relevance (line 179-210) uses exponential decay.
# Edge cases: future timestamps, very old, malformed, NaN file refs.
# ---------------------------------------------------------------------------

class TestRelevanceDecayExtremes:
    """Test _compute_injection_relevance with adversarial inputs."""

    def test_future_timestamp_returns_1(self):
        """Injection queued in the future: no decay (relevance = 1.0)."""
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        rel = _compute_injection_relevance(
            "some text with no file refs", future, set()
        )
        assert rel == 1.0

    def test_very_old_timestamp_near_zero(self):
        """Injection queued 7 days ago: relevance approaches 0."""
        old = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        rel = _compute_injection_relevance(
            "check daemon.py for issues", old, set()
        )
        # 7 days = 10080 min. With file ref: lambda=0.001, exp(-0.001*10080) ~ 4e-5
        assert rel < 0.01, f"7-day-old injection should be near-zero, got {rel}"

    def test_malformed_timestamp_returns_1(self):
        """Invalid timestamp string: fallback to full relevance."""
        rel = _compute_injection_relevance(
            "some text", "not-a-timestamp", set()
        )
        assert rel == 1.0

    def test_empty_string_timestamp_returns_1(self):
        rel = _compute_injection_relevance("text", "", set())
        assert rel == 1.0

    def test_file_ref_matching_touched_accelerates_decay(self):
        """When injection references a file that has been edited, decay is faster."""
        now = datetime.now(timezone.utc)
        queued = (now - timedelta(hours=2)).isoformat()

        # With file ref matching touched files
        rel_matched = _compute_injection_relevance(
            "check daemon.py:42 for the issue", queued,
            {"daemon.py"}, now=now,
        )
        # Without matching
        rel_unmatched = _compute_injection_relevance(
            "check daemon.py:42 for the issue", queued,
            {"other.py"}, now=now,
        )
        assert rel_matched < rel_unmatched, (
            f"Matched file should decay faster: {rel_matched} vs {rel_unmatched}"
        )

    def test_no_file_refs_slower_decay(self):
        """Abstract ideas (no file refs) decay with 23-hour half-life."""
        now = datetime.now(timezone.utc)
        queued = (now - timedelta(hours=12)).isoformat()

        rel_abstract = _compute_injection_relevance(
            "Consider using a monadic error handling pattern", queued,
            set(), now=now,
        )
        rel_concrete = _compute_injection_relevance(
            "Fix daemon.py:42 — missing null check", queued,
            set(), now=now,
        )
        assert rel_abstract > rel_concrete, (
            f"Abstract ideas should decay slower: {rel_abstract} vs {rel_concrete}"
        )

    def test_type_multiplier_architectural_slower(self):
        """Architectural ideas get 1.5x type multiplier (slower effective decay)."""
        arch_mult = _injection_type_multiplier(
            "[SENTINEL] Architectural pattern: consider event sourcing"
        )
        hotpath_mult = _injection_type_multiplier(
            "[SENTINEL] hot-path warning: file read storm detected"
        )
        assert arch_mult == 1.5
        assert hotpath_mult == 0.7


# ---------------------------------------------------------------------------
# STRESS TEST 6: Compact summary truncation under character budget
#
# _compact_summary (line 132-166) produces condensed versions for oversized
# injections. Edge cases: tiny max_len, empty text, no content line.
# ---------------------------------------------------------------------------

class TestCompactSummaryTruncation:
    """Test _compact_summary with adversarial inputs."""

    def test_zero_max_len_does_not_crash(self):
        """max_len=0 should not crash; available clamped to 50."""
        result = _compact_summary(
            "[SENTINEL:OT] Some finding\nWith details", "test-id", max_len=0
        )
        assert "test-id" in result  # pointer should be present

    def test_empty_text(self):
        """Empty injection text should produce a pointer-only summary."""
        result = _compact_summary("", "test-id", max_len=300)
        assert "test-id" in result

    def test_single_line_no_content(self):
        """Text with only a tag line and no content line."""
        result = _compact_summary(
            "[SENTINEL:ORANGE_TEAM] The only line", "ot-single", max_len=300
        )
        assert "[SENTINEL:ORANGE_TEAM]" in result
        assert "ot-single" in result

    def test_oversized_truncated_with_ellipsis(self):
        """Long text truncated to max_len with ... suffix."""
        long_text = "[SENTINEL:OT] Tag line\n" + "x" * 5000
        result = _compact_summary(long_text, "ot-long", max_len=200)
        assert len(result) <= 200 + 50  # some slack for pointer
        assert "..." in result

    def test_pointer_includes_char_count(self):
        """Pointer should include the actual char count of the full text."""
        text = "[SENTINEL:OT] Tag\nContent here\n" + "y" * 3000
        result = _compact_summary(text, "ot-ptr", max_len=300)
        # Pointer format: [FULL SPEC: NNNN chars -- ...]
        assert str(len(text)) in result

    def test_preserves_tag_and_first_content_line(self):
        """Tag line and first content line should appear in output."""
        text = "[SENTINEL:PROMPT_FORGE] Refactoring spec\nSplit daemon_injection.py into 3 modules\nDetails follow..."
        result = _compact_summary(text, "pf-spec", max_len=500)
        assert "[SENTINEL:PROMPT_FORGE]" in result
        assert "Split daemon_injection" in result
