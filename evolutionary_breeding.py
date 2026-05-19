"""Evolutionary breeding ground — temperature variants compete via sandbox.

Multiple workers with same spec but different "temperatures" (conservative
to radical) compete. Sandbox evaluates all, selects top-K.

Temperature maps to perturbation sigma:
  Conservative (0.1): sigma *= 0.5 — fine-tuning
  Moderate (0.5): sigma *= 1.0 — standard exploration
  Radical (1.0): sigma *= 2.0 — aggressive exploration

Fitness = sandbox GRPO final_score.
Selection = top-K by fitness.
Mutation = temperature shift ±0.1.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

import config
from sandbox import SandboxManager, simulate_grpo


@dataclass
class Variant:
    temperature: float
    prompt_modifier: str
    fitness: float = 0.0
    trajectory_score: float = 0.0


def breed_variants(
    project: str,
    mode: str,
    n_variants: int = 5,
    n_sim_iters: int = 10,
    top_k: int = 2,
) -> list[Variant]:
    """Evolutionary selection: multiple temperature variants compete."""
    manager = SandboxManager()
    variants = [
        Variant(
            temperature=0.1 + (i / max(n_variants - 1, 1)) * 0.9,
            prompt_modifier=f"exploration_level={0.1 + (i / max(n_variants - 1, 1)) * 0.9:.1f}",
        )
        for i in range(n_variants)
    ]

    for v in variants:
        sb = manager.create(
            f"breed-{mode}-t{v.temperature:.1f}-{random.randint(0, 999)}",
            source_project=project,
            ttl_seconds=300,
        )
        try:
            trajectory = simulate_grpo(sb, mode, n_sim_iters)
            v.fitness = trajectory.final_score
            v.trajectory_score = trajectory.final_score
        except Exception:
            v.fitness = 0.0
        finally:
            manager.destroy(sb.name)

    variants.sort(key=lambda v: v.fitness, reverse=True)
    return variants[:top_k]


def evolve_generation(
    project: str,
    mode: str,
    parents: list[Variant],
    n_offspring: int = 5,
    n_sim_iters: int = 10,
    mutation_rate: float = 0.1,
) -> list[Variant]:
    """Produce next generation from selected parents via mutation."""
    offspring = []
    for _ in range(n_offspring):
        parent = random.choice(parents)
        child_temp = max(0.05, min(1.0, parent.temperature + random.gauss(0, mutation_rate)))
        offspring.append(Variant(
            temperature=child_temp,
            prompt_modifier=f"exploration_level={child_temp:.2f}",
        ))

    manager = SandboxManager()
    for v in offspring:
        sb = manager.create(
            f"evolve-{mode}-t{v.temperature:.2f}-{random.randint(0, 999)}",
            source_project=project,
            ttl_seconds=300,
        )
        try:
            trajectory = simulate_grpo(sb, mode, n_sim_iters)
            v.fitness = trajectory.final_score
            v.trajectory_score = trajectory.final_score
        except Exception:
            v.fitness = 0.0
        finally:
            manager.destroy(sb.name)

    all_variants = parents + offspring
    all_variants.sort(key=lambda v: v.fitness, reverse=True)
    return all_variants[:len(parents)]
