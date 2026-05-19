"""Self-Modifying Skills via GRPO -- skills that evolve based on measured outcomes.

Each skill maintains N=4 variants. Selection via softmax over GRPO-trained weights.
Mutations generated every 20 cycles from highest-weight variant.

Safety: variant_0 (original) is IMMUTABLE. Mutation diff < 30% of original.
Human review for safety-critical mutations.

Layer 5 of Vertical Cognitive Stack (VCS).
"""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from uuid import uuid4

from pydantic import BaseModel, Field

logger = logging.getLogger("sentinel.skill_evolution")


# Safety-critical patterns that require human review
SAFETY_PATTERNS = re.compile(
    r"security|auth|secret|credential|delete|force|password|token|key|encrypt",
    re.IGNORECASE,
)

# Maximum variants per skill
MAX_VARIANTS = 4

# Pilot skills for initial rollout
PILOT_SKILLS = ["tdd", "debug", "commit"]


# --- Data Models ---

class SkillVariant(BaseModel):
    """A single variant of a skill."""
    variant_id: int = 0        # 0 = original (immutable)
    content: str = ""
    weight: float = 0.25       # Softmax weight
    invocations: int = 0
    total_reward: float = 0.0
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    mutation_source: str = ""  # Which variant this was mutated from


class SkillEvolutionState(BaseModel):
    """Evolution state for a single skill."""
    skill_name: str = ""
    variants: list[SkillVariant] = Field(default_factory=list)
    temperature: float = 1.0   # Anneals from 1.0 to 0.3
    total_invocations: int = 0
    grpo_cycles: int = 0
    last_mutation_cycle: int = 0
    under_review: bool = False  # True if safety-critical mutation pending


class InvocationOutcome(BaseModel):
    """Outcome of a skill invocation."""
    skill_name: str = ""
    variant_id: int = 0
    session_id: str = ""
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    test_pass_rate: float = 0.0
    user_acceptance: bool = False
    edit_count: int = 0
    tool_call_count: int = 0
    time_to_completion_s: float = 0.0
    outcome_score: float = 0.0  # Weighted sum of metrics


class MutationType(BaseModel):
    """A proposed mutation to a skill variant."""
    mutation_type: str = ""  # "structural" | "precision" | "deletion"
    source_variant_id: int = 0
    new_content: str = ""
    diff_ratio: float = 0.0   # Fraction of text changed
    safety_review_required: bool = False


# --- Skill Evolution Engine ---

class SkillEvolutionEngine:
    """Engine for evolving skill variants via GRPO."""

    MUTATION_INTERVAL = 20     # GRPO cycles between mutations
    TEMP_ANNEAL_RATE = 0.98    # Per-invocation temperature decay
    TEMP_MIN = 0.3
    WEIGHT_FLOOR = 0.05        # Minimum weight per variant
    MAX_DIFF_RATIO = 0.30      # Maximum mutation diff

    def __init__(self, state_dir: Path):
        self._state_dir = state_dir
        self._skills_path = state_dir / "skill_evolution.json"
        self._invocation_log = state_dir / "skill_invocations.jsonl"
        self._mutation_log = state_dir / "skill_mutations.jsonl"
        self._skills: dict[str, SkillEvolutionState] = {}
        self._load()

    def _load(self) -> None:
        if self._skills_path.exists():
            try:
                data = json.loads(self._skills_path.read_text())
                for name, sdata in data.items():
                    self._skills[name] = SkillEvolutionState.model_validate(sdata)
            except (json.JSONDecodeError, Exception):
                pass

    def _save(self) -> None:
        self._skills_path.parent.mkdir(parents=True, exist_ok=True)
        data = {name: s.model_dump(mode="json") for name, s in self._skills.items()}
        tmp = self._skills_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, default=str))
        tmp.rename(self._skills_path)

    def register_skill(self, skill_name: str, original_content: str) -> SkillEvolutionState:
        """Register a skill for evolution with its original content."""
        if skill_name in self._skills:
            return self._skills[skill_name]

        variants = [
            SkillVariant(variant_id=0, content=original_content, weight=0.25),
        ]
        # Initialize 3 empty variant slots
        for i in range(1, MAX_VARIANTS):
            variants.append(SkillVariant(variant_id=i, content=original_content, weight=0.25))

        state = SkillEvolutionState(
            skill_name=skill_name,
            variants=variants,
        )
        self._skills[skill_name] = state
        self._save()
        return state

    def select_variant(self, skill_name: str) -> tuple[int, str]:
        """Select a variant via softmax(weights / temperature).

        Returns: (variant_id, variant_content)
        """
        state = self._skills.get(skill_name)
        if not state or not state.variants:
            return 0, ""

        # Softmax selection
        temp = max(state.temperature, self.TEMP_MIN)
        weights = [v.weight / temp for v in state.variants]
        max_w = max(weights)
        exp_weights = [math.exp(w - max_w) for w in weights]
        total = sum(exp_weights)
        probs = [ew / total for ew in exp_weights]

        # Sample from distribution
        import random
        r = random.random()
        cumulative = 0.0
        selected_idx = 0
        for i, p in enumerate(probs):
            cumulative += p
            if r <= cumulative:
                selected_idx = i
                break

        variant = state.variants[selected_idx]
        variant.invocations += 1
        state.total_invocations += 1

        # Anneal temperature
        state.temperature = max(self.TEMP_MIN, state.temperature * self.TEMP_ANNEAL_RATE)

        self._save()
        return variant.variant_id, variant.content

    def record_outcome(self, outcome: InvocationOutcome) -> None:
        """Record an invocation outcome and update GRPO weights."""
        state = self._skills.get(outcome.skill_name)
        if not state:
            return

        # Compute outcome score (weighted metrics)
        score = (
            0.3 * outcome.test_pass_rate +
            0.25 * (1.0 if outcome.user_acceptance else 0.0) +
            0.15 * max(0, 1.0 - outcome.edit_count / 20) +
            0.15 * max(0, 1.0 - outcome.tool_call_count / 50) +
            0.15 * max(0, 1.0 - outcome.time_to_completion_s / 600)
        )
        outcome.outcome_score = max(0.0, min(1.0, score))

        # GRPO update: advantage = score - group_mean
        group_scores = [v.total_reward / max(v.invocations, 1) for v in state.variants]
        group_mean = sum(group_scores) / max(len(group_scores), 1)
        advantage = outcome.outcome_score - group_mean

        # Update selected variant weight
        if 0 <= outcome.variant_id < len(state.variants):
            variant = state.variants[outcome.variant_id]
            variant.total_reward += outcome.outcome_score
            lr = 0.1
            variant.weight += lr * advantage
            variant.weight = max(self.WEIGHT_FLOOR, variant.weight)

        # Normalize weights
        total_weight = sum(v.weight for v in state.variants)
        if total_weight > 0:
            for v in state.variants:
                v.weight /= total_weight

        # Enforce floor
        for v in state.variants:
            if v.weight < self.WEIGHT_FLOOR:
                v.weight = self.WEIGHT_FLOOR
        # Re-normalize after floor enforcement
        total_weight = sum(v.weight for v in state.variants)
        for v in state.variants:
            v.weight /= total_weight

        state.grpo_cycles += 1

        # Log invocation
        self._log_invocation(outcome)
        self._save()

    def should_mutate(self, skill_name: str) -> bool:
        """Check if a skill is due for mutation."""
        state = self._skills.get(skill_name)
        if not state:
            return False
        return (state.grpo_cycles - state.last_mutation_cycle) >= self.MUTATION_INTERVAL

    def propose_mutation(self, skill_name: str, mutation_type: str = "precision") -> Optional[MutationType]:
        """Propose a mutation of the highest-weight variant.

        Mutation types:
        - structural: reorder steps
        - precision: add specificity
        - deletion: remove poor-performing steps
        """
        state = self._skills.get(skill_name)
        if not state or not state.variants:
            return None

        # Find highest-weight variant (excluding original)
        non_original = [v for v in state.variants if v.variant_id > 0]
        if not non_original:
            return None

        source = max(non_original, key=lambda v: v.weight)
        original = state.variants[0]

        # Compute diff ratio (prevent runaway drift)
        original_words = set(original.content.lower().split())
        source_words = set(source.content.lower().split())
        if original_words:
            diff_ratio = 1.0 - len(original_words & source_words) / len(original_words)
        else:
            diff_ratio = 0.0

        # Safety check
        safety_review = bool(SAFETY_PATTERNS.search(source.content))

        return MutationType(
            mutation_type=mutation_type,
            source_variant_id=source.variant_id,
            new_content=source.content,  # In production: LLM generates mutation
            diff_ratio=diff_ratio,
            safety_review_required=safety_review,
        )

    def apply_mutation(self, skill_name: str, mutation: MutationType) -> bool:
        """Apply a mutation, replacing the lowest-weight variant."""
        state = self._skills.get(skill_name)
        if not state:
            return False

        # Safety gate
        if mutation.diff_ratio > self.MAX_DIFF_RATIO:
            logger.warning("Mutation rejected: diff_ratio %.2f > %.2f",
                           mutation.diff_ratio, self.MAX_DIFF_RATIO)
            return False

        if mutation.safety_review_required:
            state.under_review = True
            self._save()
            logger.info("Mutation queued for human review: %s", skill_name)
            return False

        # Find lowest-weight non-original variant
        replaceable = [v for v in state.variants if v.variant_id > 0]
        if not replaceable:
            return False

        target = min(replaceable, key=lambda v: v.weight)
        target.content = mutation.new_content
        target.weight = 0.15  # Give it a chance
        target.invocations = 0
        target.total_reward = 0.0
        target.mutation_source = f"v{mutation.source_variant_id}"
        target.created_at = datetime.now(timezone.utc)

        state.last_mutation_cycle = state.grpo_cycles

        # Re-normalize
        total_weight = sum(v.weight for v in state.variants)
        for v in state.variants:
            v.weight /= total_weight

        self._log_mutation(skill_name, mutation)
        self._save()
        return True

    def check_regression(self, skill_name: str, lookback_cycles: int = 30) -> bool:
        """Check if all evolved variants perform worse than original.

        If so, RESET to uniform weights (safety net).
        """
        state = self._skills.get(skill_name)
        if not state or state.grpo_cycles < lookback_cycles:
            return False

        original = state.variants[0]
        original_score = original.total_reward / max(original.invocations, 1)

        all_worse = True
        for v in state.variants[1:]:
            if v.invocations > 5:
                v_score = v.total_reward / max(v.invocations, 1)
                if v_score >= original_score:
                    all_worse = False
                    break

        if all_worse:
            # Reset to uniform weights
            for v in state.variants:
                v.weight = 1.0 / len(state.variants)
            self._save()
            logger.warning("Skill %s regression detected: resetting to uniform weights", skill_name)
            return True

        return False

    def get_state(self, skill_name: str) -> Optional[SkillEvolutionState]:
        return self._skills.get(skill_name)

    def list_skills(self) -> list[str]:
        return list(self._skills.keys())

    def stats(self) -> dict:
        return {
            "skills_under_evolution": len(self._skills),
            "total_invocations": sum(s.total_invocations for s in self._skills.values()),
            "total_grpo_cycles": sum(s.grpo_cycles for s in self._skills.values()),
            "skills_under_review": sum(1 for s in self._skills.values() if s.under_review),
        }

    def _log_invocation(self, outcome: InvocationOutcome) -> None:
        self._invocation_log.parent.mkdir(parents=True, exist_ok=True)
        with self._invocation_log.open("a") as f:
            f.write(outcome.model_dump_json() + "\n")

    def _log_mutation(self, skill_name: str, mutation: MutationType) -> None:
        self._mutation_log.parent.mkdir(parents=True, exist_ok=True)
        with self._mutation_log.open("a") as f:
            f.write(json.dumps({
                "skill": skill_name,
                "type": mutation.mutation_type,
                "source": mutation.source_variant_id,
                "diff_ratio": mutation.diff_ratio,
                "ts": datetime.now(timezone.utc).isoformat(),
            }) + "\n")


# --- Module-level API ---

_engines: dict[str, SkillEvolutionEngine] = {}


def get_engine(state_dir: Path) -> SkillEvolutionEngine:
    key = str(state_dir)
    if key not in _engines:
        _engines[key] = SkillEvolutionEngine(state_dir)
    return _engines[key]
