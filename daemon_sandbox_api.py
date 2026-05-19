"""Sandbox API endpoints for the Sentinel daemon.

Provides REST interface to sandbox operations: create, destroy, compare,
promote, simulate GRPO, simulate injection, interference detection, stale triage.
"""

from __future__ import annotations

import logging
from fastapi import FastAPI

from daemon_state import DaemonState
from sandbox import (
    SandboxManager, SandboxType,
    simulate_grpo, simulate_injection, simulate_interference,
    triage_stale_batch,
)

logger = logging.getLogger("sentinel")


def register_sandbox_routes(app: FastAPI, ds: DaemonState) -> None:
    """Register /sandbox/* routes on the Sentinel daemon."""

    manager = SandboxManager()

    @app.post("/sandbox/create")
    async def sandbox_create(body: dict) -> dict:
        name = body.get("name", "")
        sandbox_type = SandboxType(body.get("type", "state_only"))
        project = body.get("project", "")
        ttl = body.get("ttl_seconds", 3600)
        if not name:
            return {"error": "name required"}
        try:
            inst = manager.create(name, sandbox_type, source_project=project, ttl_seconds=ttl)
            return {"status": "created", "name": inst.name, "state_dir": str(inst.state_dir)}
        except (ValueError, RuntimeError) as e:
            return {"error": str(e)}

    @app.post("/sandbox/destroy/{name}")
    async def sandbox_destroy(name: str) -> dict:
        ok = manager.destroy(name)
        return {"status": "destroyed" if ok else "not_found", "name": name}

    @app.get("/sandbox/list")
    async def sandbox_list() -> dict:
        instances = manager.list_all()
        return {
            "sandboxes": [
                {
                    "name": s.name,
                    "type": s.sandbox_type.value,
                    "created_at": s.created_at,
                    "state_dir": str(s.state_dir),
                }
                for s in instances
            ],
            "count": len(instances),
        }

    @app.get("/sandbox/compare/{name}")
    async def sandbox_compare(name: str) -> dict:
        return manager.compare(name)

    @app.post("/sandbox/promote/{name}")
    async def sandbox_promote(name: str) -> dict:
        import os
        if os.environ.get("SANDBOX_PROMOTE_ENABLED", "").lower() not in ("true", "1"):
            return {"error": "promote is disabled. Set SANDBOX_PROMOTE_ENABLED=true to enable.", "status": "blocked"}
        return manager.promote(name)

    @app.post("/sandbox/simulate-grpo")
    async def sandbox_simulate_grpo(body: dict) -> dict:
        name = body.get("sandbox", "")
        mode = body.get("mode", "prompt_forge")
        n_iters = body.get("iterations", 10)
        inst = manager.get(name)
        if not inst:
            return {"error": f"Sandbox '{name}' not found"}
        traj = simulate_grpo(inst, mode, n_iters)
        return {
            "mode": traj.mode,
            "iterations": traj.iterations,
            "orbit": traj.orbit[-20:],
            "final_weights": traj.final_weights,
            "convergence_gap": traj.convergence_gap,
            "phases": traj.phases,
            "final_score": traj.final_score,
        }

    @app.post("/sandbox/simulate-injection")
    async def sandbox_simulate_injection(body: dict) -> dict:
        name = body.get("sandbox", "")
        text = body.get("text", "")
        mode = body.get("mode", "prompt_forge")
        confidence = body.get("confidence", 0.9)
        n_iters = body.get("iterations", 5)
        inst = manager.get(name)
        if not inst:
            return {"error": f"Sandbox '{name}' not found"}
        impact = simulate_injection(inst, text, mode, confidence, n_iters)
        return {
            "insight_id": impact.insight_id,
            "mode": impact.mode,
            "quality_delta": round(impact.quality_delta, 4),
            "convergence_delta": round(impact.convergence_delta, 4),
        }

    @app.post("/sandbox/interference")
    async def sandbox_interference(body: dict) -> dict:
        project = body.get("project", "")
        inj_a = body.get("injection_a", {})
        inj_b = body.get("injection_b", {})
        n_iters = body.get("iterations", 5)
        if not inj_a or not inj_b:
            return {"error": "injection_a and injection_b required"}
        result = simulate_interference(manager, project, inj_a, inj_b, n_iters)
        return {
            "classification": result.classification,
            "delta_a_only": round(result.delta_a_only, 4),
            "delta_b_only": round(result.delta_b_only, 4),
            "delta_both": round(result.delta_both, 4),
            "synergy": round(result.synergy, 4),
        }

    @app.post("/sandbox/ab-test")
    async def sandbox_ab_test(body: dict) -> dict:
        """A/B test two proposals via sandbox simulation.

        Creates a sandbox per proposal, runs simulate_injection with correct
        argument types, compares quality deltas.
        """
        proposal_a = body.get("proposal_a", {})
        proposal_b = body.get("proposal_b", {})
        n_iters = body.get("iterations", 5)
        if not proposal_a or not proposal_b:
            return {"error": "proposal_a and proposal_b required"}

        sandbox_a = manager.create("ab-test-a")
        sandbox_b = manager.create("ab-test-b")
        try:
            impact_a = simulate_injection(
                sandbox_a,
                injection_text=proposal_a.get("text", ""),
                injection_mode=proposal_a.get("mode", "arch_sentinel"),
                confidence=proposal_a.get("confidence", 0.7),
                n_iterations=n_iters,
            )
            impact_b = simulate_injection(
                sandbox_b,
                injection_text=proposal_b.get("text", ""),
                injection_mode=proposal_b.get("mode", "arch_sentinel"),
                confidence=proposal_b.get("confidence", 0.7),
                n_iterations=n_iters,
            )

            winner = "a" if impact_a.quality_delta >= impact_b.quality_delta else "b"
            margin = abs(impact_a.quality_delta - impact_b.quality_delta)

            return {
                "winner": winner,
                "margin": round(margin, 4),
                "proposal_a": {
                    "quality_delta": round(impact_a.quality_delta, 4),
                    "convergence_delta": round(impact_a.convergence_delta, 4),
                },
                "proposal_b": {
                    "quality_delta": round(impact_b.quality_delta, 4),
                    "convergence_delta": round(impact_b.convergence_delta, 4),
                },
                "recommendation": f"Proposal {winner.upper()} is preferred (margin: {margin:.4f})"
                                  if margin > 0.02 else "No significant difference — either proposal is viable",
            }
        finally:
            manager.destroy("ab-test-a")
            manager.destroy("ab-test-b")

    @app.post("/sandbox/triage-stale")
    async def sandbox_triage_stale(body: dict) -> dict:
        project = body.get("project", "")
        top_n = body.get("top_n", 10)
        n_iters = body.get("iterations", 5)
        results = triage_stale_batch(manager, project, top_n, n_iters)
        return {
            "results": [
                {
                    "insight_id": r.insight_id,
                    "predicted_impact": round(r.predicted_impact, 4),
                    "recommendation": r.recommendation,
                }
                for r in results
            ],
            "count": len(results),
            "resurrect_count": sum(1 for r in results if r.recommendation == "resurrect"),
        }

    @app.get("/sandbox/prediction-accuracy")
    async def sandbox_prediction_accuracy() -> dict:
        """Simulation fidelity: Pearson correlation(predicted, actual)."""
        from sandbox_events import SandboxEventLog
        log = SandboxEventLog(ds.global_state.state_dir)
        return log.compute_prediction_accuracy()

    @app.get("/sandbox/dream-results")
    async def sandbox_dream_results() -> dict:
        """Results from the last sleep cycle dream phase."""
        s = ds.resolve_state_for_query("")
        dream_events = []
        log_path = s.state_dir / "event_log.jsonl"
        if log_path.exists():
            for line in log_path.read_text().strip().split("\n")[-100:]:
                try:
                    import json as _json
                    e = _json.loads(line)
                    if e.get("type") == "dream_resurrections" or "dream-" in str(e.get("data", {}).get("insight_id", "")):
                        dream_events.append(e)
                except Exception:
                    continue
        return {"dream_events": dream_events[-10:], "count": len(dream_events)}

    @app.post("/sandbox/cegl-cycle")
    async def sandbox_cegl_cycle(body: dict) -> dict:
        """Manually trigger a CEGL cycle."""
        from cegl_cycle import CEGLCycle
        project = body.get("project", "")
        trigger = body.get("trigger", "manual")
        cycle = CEGLCycle(project)
        result = cycle.run(trigger=trigger)
        return {
            "pillars_executed": result.pillars_executed,
            "duration_ms": round(result.total_duration_ms, 1),
            "convergence": result.convergence_prediction,
            "evaluator_examples": result.evaluator_examples_generated,
            "gradient_sigma": result.gradient_best_sigma,
            "learning": result.learning_best_config,
        }

    @app.post("/sandbox/counterfactual")
    async def sandbox_counterfactual(body: dict) -> dict:
        """Time machine: what if this stale finding had been applied when fresh?"""
        from time_machine import counterfactual_analysis
        project = body.get("project", "")
        stale_entry = body.get("stale_entry", {})
        if not stale_entry:
            return {"error": "stale_entry required"}
        return counterfactual_analysis(project, stale_entry)

    @app.post("/sandbox/breed")
    async def sandbox_breed(body: dict) -> dict:
        """Evolutionary breeding: temperature variants compete."""
        from evolutionary_breeding import breed_variants
        project = body.get("project", "")
        mode = body.get("mode", "arch_sentinel")
        n = body.get("n_variants", 5)
        winners = breed_variants(project, mode, n_variants=n)
        return {
            "winners": [
                {"temperature": w.temperature, "fitness": round(w.fitness, 4)}
                for w in winners
            ],
        }

    @app.post("/sandbox/optimal-chain")
    async def sandbox_optimal_chain(body: dict) -> dict:
        """Find optimal application order for stale findings."""
        from sandbox_chains import find_optimal_chain
        project = body.get("project", "")
        entries = body.get("stale_entries", [])
        mode = body.get("mode", "")
        result = find_optimal_chain(project, entries, mode)
        return {
            "optimal_order": result.optimal_order,
            "total_delta": round(result.total_quality_delta, 4),
            "per_step": [round(d, 4) for d in result.per_step_deltas],
            "orderings_tested": result.orderings_tested,
        }

    @app.get("/sandbox/neural-cutover")
    async def sandbox_neural_cutover() -> dict:
        """Neural↔heuristic cutover status."""
        from neural_cutover import NeuralCutoverManager
        return NeuralCutoverManager().get_status()

    @app.get("/sandbox/synthetic-data-stats")
    async def sandbox_synthetic_stats() -> dict:
        """Synthetic training data generation statistics."""
        from synthetic_data_generator import SyntheticDataGenerator
        return SyntheticDataGenerator().stats()
