"""Sandbox chains — find optimal application order for stale findings.

Given a set of stale findings {A, B, C}, simulate all orderings
to find the sequence that maximizes quality improvement.

Pruning: beam search (keep top-K partial orderings) to handle
combinatorial explosion (10 findings = 3.6M permutations).

Integration: called from sleep_cycle.py or manual triage.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field

import config
from sandbox import SandboxManager, simulate_injection, simulate_grpo


@dataclass
class ChainResult:
    optimal_order: list[str]  # insight_ids in optimal application order
    total_quality_delta: float = 0.0
    per_step_deltas: list[float] = field(default_factory=list)
    orderings_tested: int = 0


def find_optimal_chain(
    project: str,
    stale_entries: list[dict],
    mode: str = "",
    n_sim_iters: int = 5,
    beam_width: int = 3,
) -> ChainResult:
    """Find optimal application order for stale findings via beam search.

    Beam search: at each step, keep top beam_width partial orderings.
    For N findings: tests ~N * beam_width simulations (not N! full permutations).
    """
    if not stale_entries:
        return ChainResult(optimal_order=[])

    if not mode:
        mode = stale_entries[0].get("mode", "prompt_forge")

    # For small sets (≤4), exhaustive search is feasible
    if len(stale_entries) <= 4:
        return _exhaustive_search(project, stale_entries, mode, n_sim_iters)

    return _beam_search(project, stale_entries, mode, n_sim_iters, beam_width)


def _exhaustive_search(
    project: str,
    entries: list[dict],
    mode: str,
    n_sim_iters: int,
) -> ChainResult:
    """Try all permutations for small sets."""
    manager = SandboxManager()
    best_order: list[str] = []
    best_delta = -float("inf")
    best_per_step: list[float] = []
    tested = 0

    ids = [e.get("insight_id", f"stale-{i}") for i, e in enumerate(entries)]
    entry_map = {eid: e for eid, e in zip(ids, entries)}

    for perm in itertools.permutations(ids):
        sb = manager.create(
            f"chain-exhaust-{tested}",
            source_project=project,
            ttl_seconds=300,
        )
        try:
            baseline = simulate_grpo(sb, mode, n_sim_iters)
            cumulative_delta = 0.0
            step_deltas = []

            for eid in perm:
                entry = entry_map[eid]
                impact = simulate_injection(
                    sb,
                    entry.get("injectable_text", ""),
                    mode,
                    entry.get("confidence", 0.5),
                    n_sim_iters,
                )
                cumulative_delta += impact.quality_delta
                step_deltas.append(impact.quality_delta)

            if cumulative_delta > best_delta:
                best_delta = cumulative_delta
                best_order = list(perm)
                best_per_step = step_deltas

            tested += 1
        except Exception:
            tested += 1
        finally:
            manager.destroy(sb.name)

    return ChainResult(
        optimal_order=best_order,
        total_quality_delta=best_delta,
        per_step_deltas=best_per_step,
        orderings_tested=tested,
    )


def _beam_search(
    project: str,
    entries: list[dict],
    mode: str,
    n_sim_iters: int,
    beam_width: int,
) -> ChainResult:
    """Beam search for large sets. Keeps top-K partial orderings at each step."""
    manager = SandboxManager()
    ids = [e.get("insight_id", f"stale-{i}") for i, e in enumerate(entries)]
    entry_map = {eid: e for eid, e in zip(ids, entries)}
    tested = 0

    # Beam: list of (order_so_far, cumulative_delta, per_step_deltas)
    beam: list[tuple[list[str], float, list[float]]] = [([], 0.0, [])]

    remaining_ids = set(ids)

    for step in range(len(ids)):
        candidates: list[tuple[list[str], float, list[float]]] = []

        for partial_order, cum_delta, step_deltas in beam:
            used = set(partial_order)
            available = remaining_ids - used

            for next_id in available:
                sb = manager.create(
                    f"chain-beam-s{step}-{tested}",
                    source_project=project,
                    ttl_seconds=300,
                )
                try:
                    entry = entry_map[next_id]
                    impact = simulate_injection(
                        sb,
                        entry.get("injectable_text", ""),
                        mode,
                        entry.get("confidence", 0.5),
                        n_sim_iters,
                    )
                    new_order = partial_order + [next_id]
                    new_delta = cum_delta + impact.quality_delta
                    new_steps = step_deltas + [impact.quality_delta]
                    candidates.append((new_order, new_delta, new_steps))
                    tested += 1
                except Exception:
                    tested += 1
                finally:
                    manager.destroy(sb.name)

        # Keep top beam_width candidates
        candidates.sort(key=lambda c: c[1], reverse=True)
        beam = candidates[:beam_width]

        if not beam:
            break

    if beam:
        best = beam[0]
        return ChainResult(
            optimal_order=best[0],
            total_quality_delta=best[1],
            per_step_deltas=best[2],
            orderings_tested=tested,
        )

    return ChainResult(optimal_order=ids, orderings_tested=tested)
