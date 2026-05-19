"""Cross-project pattern transfer — Bayesian learning priors.

SOS framing: Pattern transfer implements SOS morphisms (Theorem 3.15).
A morphism φ: S_source → S_target maps the evaluator, distance, and
constraints between projects. Convergence in the source SOS transfers
to the target via φ — patterns that converged in one project provide
warm-start priors for another. The exponential decay on transferred
confidence (transfer_decay) models the morphism's fidelity: universal
patterns (decay=0) are exact morphisms, while scoring priors (decay>0)
are approximate morphisms that lose fidelity over target-local iterations.

Extracts validated behavioral patterns from mature projects.
Seeds them as soft priors in new projects.
Patterns decay if not validated locally.

3 tiers:
- Universal (decay=0): Claude Code behavior constants
- Behavioral (decay=0.02): system configuration defaults
- Scoring priors (decay=0.03-0.05): mode-specific adoption patterns
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import config
from state import StateManager


class TransferablePattern:
    """A pattern extracted from a source project, transferable to others."""

    def __init__(
        self,
        pattern_id: str,
        pattern_type: str,  # 'universal' | 'behavioral' | 'scoring_prior'
        description: str,
        source_project: str,
        confidence: float,
        evidence: dict,
        transfer_decay: float = 0.0,
    ):
        self.pattern_id = pattern_id
        self.pattern_type = pattern_type
        self.description = description
        self.source_project = source_project
        self.confidence = confidence
        self.evidence = evidence
        self.transfer_decay = transfer_decay
        self.created_at = datetime.now(timezone.utc)

    def current_confidence(self, target_turns: int) -> float:
        """Compute decayed confidence based on target project's turn count."""
        if self.transfer_decay <= 0:
            return self.confidence
        return self.confidence * math.exp(-self.transfer_decay * target_turns)

    def to_dict(self) -> dict:
        return {
            'pattern_id': self.pattern_id,
            'pattern_type': self.pattern_type,
            'description': self.description,
            'source_project': self.source_project,
            'confidence': self.confidence,
            'evidence': self.evidence,
            'transfer_decay': self.transfer_decay,
            'created_at': self.created_at.isoformat(),
        }


def extract_patterns(state: StateManager, project_id: str) -> list[TransferablePattern]:
    """Extract transferable patterns from a mature project.

    Only extracts from projects with 20+ scored turns.
    """
    scoring = state.read_scoring_history(n=200)
    if len(scoring) < 20:
        return []

    patterns = []

    # Pattern: Quality by tool diversity
    diverse_turns = [s for s in scoring if len(set(s.get('tools_used', []))) >= 3]
    mono_turns = [s for s in scoring if len(s.get('tools_used', [])) >= 4 and len(set(s.get('tools_used', []))) <= 1]
    if diverse_turns and mono_turns:
        diverse_q = sum(s.get('response_quality', 0.5) for s in diverse_turns) / len(diverse_turns)
        mono_q = sum(s.get('response_quality', 0.5) for s in mono_turns) / len(mono_turns)
        if diverse_q - mono_q > 0.1:
            patterns.append(TransferablePattern(
                pattern_id=f'{project_id}-tool-diversity',
                pattern_type='scoring_prior',
                description=f'Tool diversity predicts quality: diverse={diverse_q:.2f} vs monotonous={mono_q:.2f}',
                source_project=project_id,
                confidence=min(0.9, 0.5 + (diverse_q - mono_q)),
                evidence={'diverse_q': diverse_q, 'mono_q': mono_q, 'n_diverse': len(diverse_turns), 'n_mono': len(mono_turns)},
                transfer_decay=0.0,
            ))

    # Pattern: Read storm quality cliff
    read_heavy = [s for s in scoring if sum(1 for t in s.get('tools_used', []) if t == 'Read') >= 5]
    read_light = [s for s in scoring if sum(1 for t in s.get('tools_used', []) if t == 'Read') <= 2]
    if read_heavy and read_light:
        heavy_q = sum(s.get('response_quality', 0.5) for s in read_heavy) / len(read_heavy)
        light_q = sum(s.get('response_quality', 0.5) for s in read_light) / len(read_light)
        if light_q - heavy_q > 0.15:
            patterns.append(TransferablePattern(
                pattern_id=f'{project_id}-read-storm-cliff',
                pattern_type='universal',
                description=f'Read storm cliff: 5+ reads avg {heavy_q:.2f} vs 0-2 reads avg {light_q:.2f}',
                source_project=project_id,
                confidence=0.92,
                evidence={'heavy_q': heavy_q, 'light_q': light_q, 'cliff_delta': light_q - heavy_q},
                transfer_decay=0.0,
            ))

    # Pattern: Adoption mode preferences
    mode_adoptions: dict[str, int] = {}
    mode_deliveries: dict[str, int] = {}
    for s in scoring:
        for a in s.get('adopted', []):
            m = a.get('mode', '')
            if m:
                mode_adoptions[m] = mode_adoptions.get(m, 0) + 1

    deliveries = state.read_injection_deliveries(n=200)
    for d in deliveries:
        m = d.get('mode', '')
        if m:
            mode_deliveries[m] = mode_deliveries.get(m, 0) + 1

    for mode in mode_adoptions:
        delivered = mode_deliveries.get(mode, 0)
        if delivered >= 3:
            density = mode_adoptions[mode] / delivered
            if density > 0.3:
                patterns.append(TransferablePattern(
                    pattern_id=f'{project_id}-{mode}-adoption-density',
                    pattern_type='scoring_prior',
                    description=f'{mode} adoption density {density:.0%} ({mode_adoptions[mode]}/{delivered})',
                    source_project=project_id,
                    confidence=min(0.8, 0.3 + density),
                    evidence={'mode': mode, 'adopted': mode_adoptions[mode], 'delivered': delivered, 'density': density},
                    transfer_decay=0.03,
                ))

    # Pattern: Correction predictors
    corrections = [s for s in scoring if s.get('user_correction')]
    if corrections and len(corrections) >= 3:
        correction_tools: dict[str, int] = {}
        for s in corrections:
            for t in s.get('tools_used', []):
                correction_tools[t] = correction_tools.get(t, 0) + 1
        dominant_tool = max(correction_tools, key=correction_tools.get) if correction_tools else ''
        if dominant_tool:
            patterns.append(TransferablePattern(
                pattern_id=f'{project_id}-correction-predictor',
                pattern_type='scoring_prior',
                description=f'{dominant_tool}-heavy turns precede corrections ({len(corrections)} corrections analyzed)',
                source_project=project_id,
                confidence=0.65,
                evidence={'dominant_tool': dominant_tool, 'corrections': len(corrections), 'tool_counts': correction_tools},
                transfer_decay=0.02,
            ))

    return patterns


def seed_patterns(
    patterns: list[TransferablePattern],
    target_state: StateManager,
    target_project_id: str,
) -> int:
    """Seed extracted patterns into a target project's context library.

    Patterns are stored as insight_miner context entries with a [TRANSFERRED] tag.
    Returns count of seeded patterns.
    """
    from models import ContextEntry
    seeded = 0

    existing = target_state.read_context_library('insight_miner')
    existing_content = {e.content for e in existing}

    for pattern in patterns:
        if any(pattern.pattern_id in c for c in existing_content):
            continue

        entry = ContextEntry(
            entry_type='transferred_pattern',
            mode='insight_miner',
            content=(
                f'[TRANSFERRED from {pattern.source_project}] '
                f'{pattern.description}\n'
                f'Confidence: {pattern.confidence:.2f} '
                f'(decay: {pattern.transfer_decay})\n'
                f'Evidence: {json.dumps(pattern.evidence)}\n'
                f'Pattern ID: {pattern.pattern_id}'
            ),
            confidence=pattern.confidence * 0.7,
            tags=['transferred', pattern.pattern_type, pattern.source_project],
        )
        target_state.append_context_library('insight_miner', entry)
        seeded += 1

    return seeded


def validate_transferred_patterns(
    target_state: StateManager,
    target_project_id: str,
) -> list[dict]:
    """Validate transferred patterns against target project's local data."""
    entries = target_state.read_context_library('insight_miner')
    transferred = [e for e in entries if 'transferred' in e.tags]

    if not transferred:
        return []

    scoring = target_state.read_scoring_history(n=50)
    if len(scoring) < 5:
        return []

    results = []
    for entry in transferred:
        if 'read-storm' in entry.content.lower():
            local_heavy = [s for s in scoring if sum(1 for t in s.get('tools_used', []) if t == 'Read') >= 5]
            local_light = [s for s in scoring if sum(1 for t in s.get('tools_used', []) if t == 'Read') <= 2]
            if local_heavy and local_light:
                local_delta = (
                    sum(s.get('response_quality', 0.5) for s in local_light) / len(local_light) -
                    sum(s.get('response_quality', 0.5) for s in local_heavy) / len(local_heavy)
                )
                validated = local_delta > 0.1
                results.append({
                    'pattern': entry.entry_id,
                    'validated': validated,
                    'local_evidence': {'delta': round(local_delta, 4)},
                })

    return results
