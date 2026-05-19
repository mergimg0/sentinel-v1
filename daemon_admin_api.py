"""Daemon admin API endpoints -- scorer, autoresearch, DAG, cross-project, neural, novelty.

Cold-path endpoints used by dashboards, CLI tools, and one-off operations.
Extracted from daemon_api.py to keep the core event-processing API lean.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from fastapi import FastAPI

import config
from daemon_state import DaemonState
from meta_grpo import MetaGRPO
from models import (
    DagRouteRequest, DagPlanRequest, DagPhaseRequest,
    CrossProjectTransferRequest, CrossProjectSeedRequest,
)

logger = logging.getLogger("sentinel")


def register_admin_routes(app: FastAPI, ds: DaemonState) -> None:
    """Register admin/ops routes on the app."""

    # --- Neural Scorer ---

    @app.post("/scorer/train")
    async def export_training_data(project: str = "") -> dict:
        s = ds.resolve_state_for_query(project)
        matched_project = config.match_project(project, ds.registry) if project else None
        if matched_project and matched_project in ds.project_interactions:
            all_ints = [i for sess in ds.project_interactions[matched_project].values() for i in sess]
        else:
            all_ints = [i for sess in ds.global_interactions.values() for i in sess]
        data = ds.scorer.export_training_data(all_ints, "all")
        return {
            "training_samples": len(data),
            "data": data,
            "scorer_available": ds.scorer.available,
            "circuit_breaker": ds.scorer.circuit_breaker.state,
        }

    @app.get("/scorer/status")
    async def scorer_status() -> dict:
        return {
            "available": ds.scorer.available,
            "endpoint": bool(ds.scorer.endpoint),
            "circuit_breaker": {
                "state": ds.scorer.circuit_breaker.state,
                "failure_count": ds.scorer.circuit_breaker.failure_count,
                "cycles_skipped": ds.scorer.circuit_breaker.cycles_skipped,
            },
        }

    # --- AutoResearch ---

    @app.post("/autoresearch/run")
    async def run_autoresearch(project: str = "") -> dict:
        from autoresearch import AutoResearchLoop
        s = ds.resolve_state_for_query(project)
        loop = AutoResearchLoop(state_manager=s)
        findings = loop.run_cycle()
        return {
            "cycle": loop.cycle_count,
            "findings": findings,
            "count": len(findings),
        }

    @app.get("/autoresearch/status")
    async def autoresearch_status() -> dict:
        enabled = os.environ.get("AUTORESEARCH_ENABLED", "false").lower() in ("true", "1")
        interval = int(os.environ.get("AUTORESEARCH_INTERVAL_MINUTES", "30"))
        return {
            "enabled": enabled,
            "interval_minutes": interval,
        }

    # --- Meta-AutoResearch ---

    @app.post("/meta_autoresearch/run")
    async def run_meta_autoresearch(project: str = "") -> dict:
        """Run one meta-autoresearch cycle."""
        from meta_autoresearch import MetaAutoResearch
        s = ds.resolve_state_for_query(project)
        mar = MetaAutoResearch(state_manager=s)
        result = mar.run_cycle()
        return result

    @app.get("/meta_autoresearch/multipliers")
    async def get_meta_ar_multipliers(project: str = "") -> dict:
        """Get current pattern confidence multipliers."""
        from meta_autoresearch import MetaAutoResearch
        s = ds.resolve_state_for_query(project)
        mar = MetaAutoResearch(state_manager=s)
        return {"multipliers": mar.load_multipliers()}

    # --- Coordination DAG ---

    @app.post("/dag/route")
    async def dag_route(finding: DagRouteRequest) -> dict:
        """Route a finding through the complexity router."""
        from coordination_dag import CoordinationDAG
        s = ds.resolve_state_for_query(finding.project)
        dag = CoordinationDAG(state_manager=s)
        route = dag.route(finding.model_dump())
        return {"route": route, "finding_id": finding.id or "unknown"}

    @app.post("/dag/plan")
    async def dag_plan(finding: DagPlanRequest) -> dict:
        """Plan a FULL_DAG execution for a finding."""
        from coordination_dag import CoordinationDAG
        s = ds.resolve_state_for_query(finding.project)
        dag = CoordinationDAG(state_manager=s)
        phases = dag.plan_full_dag(finding.model_dump())
        return {"phases": phases, "finding_id": finding.id or "unknown"}

    @app.post("/dag/execute_phase")
    async def dag_execute_phase(body: DagPhaseRequest) -> dict:
        """Execute a single DAG phase."""
        from coordination_dag import CoordinationDAG
        s = ds.resolve_state_for_query(body.project)
        dag = CoordinationDAG(state_manager=s)
        result = dag.execute_phase(body.phase, body.finding_id)
        return result

    @app.get("/dag/log")
    async def dag_log(project: str = "", n: int = 50) -> dict:
        """Read recent DAG execution events."""
        from coordination_dag import CoordinationDAG
        s = ds.resolve_state_for_query(project)
        dag = CoordinationDAG(state_manager=s)
        events = dag.read_dag_log(n=n)
        return {"events": events, "count": len(events)}

    # --- Research Coordination DAG (R1) ---

    @app.post("/dag/research/route")
    async def research_dag_route(finding: DagRouteRequest) -> dict:
        """Route a research finding through the research complexity router."""
        from coordination_dag_research import ResearchCoordinationDAG
        s = ds.resolve_state_for_query(finding.project)
        dag = ResearchCoordinationDAG(state_manager=s)
        route = dag.route(finding.model_dump())
        return {"route": route, "finding_id": finding.id or "unknown"}

    @app.post("/dag/research/plan")
    async def research_dag_plan(finding: DagPlanRequest) -> dict:
        """Plan a research FULL_DAG execution."""
        from coordination_dag_research import ResearchCoordinationDAG
        s = ds.resolve_state_for_query(finding.project)
        dag = ResearchCoordinationDAG(state_manager=s)
        phases = dag.plan_full_dag(finding.model_dump())
        return {"phases": phases, "finding_id": finding.id or "unknown"}

    @app.post("/dag/research/execute_phase")
    async def research_dag_execute_phase(body: DagPhaseRequest) -> dict:
        """Execute a single research DAG phase."""
        from coordination_dag_research import ResearchCoordinationDAG
        s = ds.resolve_state_for_query(body.project)
        dag = ResearchCoordinationDAG(state_manager=s)
        result = dag.execute_phase(body.phase, body.finding_id)
        return result

    @app.get("/dag/research/log")
    async def research_dag_log(project: str = "", n: int = 50) -> dict:
        """Read recent research DAG execution events."""
        from coordination_dag_research import ResearchCoordinationDAG
        s = ds.resolve_state_for_query(project)
        dag = ResearchCoordinationDAG(state_manager=s)
        events = dag.read_dag_log(n=n)
        return {"events": events, "count": len(events)}

    # --- Cross-Project Transfer ---

    @app.get("/cross_project/transferable")
    async def cross_project_transferable() -> dict:
        from cross_project import CrossProjectTransfer
        cpt = CrossProjectTransfer(state_dir=ds.global_state.state_dir.parent.parent)
        return {"transferable": cpt.detect_transferable(), "projects": cpt.list_projects()}

    @app.post("/cross_project/transfer")
    async def cross_project_transfer(body: CrossProjectTransferRequest) -> dict:
        from cross_project import CrossProjectTransfer
        cpt = CrossProjectTransfer(state_dir=ds.global_state.state_dir.parent.parent)
        result = cpt.transfer_weights(body.source, body.target, body.mode, body.confidence)
        return {"transferred": result is not None, "weights": result}

    @app.post("/cross_project/auto_seed")
    async def cross_project_auto_seed(body: CrossProjectSeedRequest) -> dict:
        from cross_project import CrossProjectTransfer
        cpt = CrossProjectTransfer(state_dir=ds.global_state.state_dir.parent.parent)
        seeded = cpt.auto_seed_new_project(body.project_id)
        return {"seeded_modes": list(seeded.keys()), "weights": seeded}

    # --- Neural Training Pipeline ---

    @app.get("/neural/readiness")
    async def neural_readiness(project: str = "") -> dict:
        from neural_training_pipeline import NeuralTrainingPipeline
        s = ds.resolve_state_for_query(project)
        pipeline = NeuralTrainingPipeline(state_dir=s.state_dir)
        return pipeline.compute_readiness()

    @app.post("/neural/export")
    async def neural_export(project: str = "") -> dict:
        from neural_training_pipeline import NeuralTrainingPipeline
        s = ds.resolve_state_for_query(project)
        pipeline = NeuralTrainingPipeline(state_dir=s.state_dir)
        dataset = pipeline.export_dataset()
        if "error" in dataset:
            return dataset
        return {"stats": dataset["stats"]}

    @app.get("/neural/training_script")
    async def neural_training_script(project: str = "") -> dict:
        from neural_training_pipeline import NeuralTrainingPipeline
        s = ds.resolve_state_for_query(project)
        pipeline = NeuralTrainingPipeline(state_dir=s.state_dir)
        return {"script": pipeline.generate_training_script()}

    # --- Novelty Engine ---

    @app.post("/novelty/scan")
    async def novelty_scan(project: str = "") -> dict:
        from novelty_engine import NoveltyEngine
        s = ds.resolve_state_for_query(project)
        engine = NoveltyEngine(state_manager=s)
        return engine.run_cycle()

    @app.get("/novelty/list")
    async def novelty_list(project: str = "", status: str = "") -> dict:
        from novelty_engine import NoveltyEngine
        s = ds.resolve_state_for_query(project)
        engine = NoveltyEngine(state_manager=s)
        novelties = engine.read_novelties(status=status or None)
        return {"novelties": novelties, "count": len(novelties)}

    @app.post("/novelty/validate")
    async def novelty_validate(project: str = "") -> dict:
        from novelty_engine import NoveltyEngine
        s = ds.resolve_state_for_query(project)
        engine = NoveltyEngine(state_manager=s)
        validations = engine.validate_implemented()
        return {"validations": validations, "count": len(validations)}

    # --- Hive Orchestrator ---

    @app.get("/hive/status")
    async def hive_status(project: str = "") -> dict:
        from worker_registry import WorkerRegistry
        s = ds.resolve_state_for_query(project)
        reg = WorkerRegistry(s.state_dir)
        return {
            "active_workers": reg.list_active(),
            "count": reg.count_active(),
            "budget_remaining": reg.budget_remaining(),
        }

    @app.post("/hive/spawn")
    async def hive_spawn(project: str = "") -> dict:
        from hive_orchestrator import HiveOrchestrator
        s = ds.resolve_state_for_query(project)
        for path in ds.registry:
            if s == ds.project_states.get(path):
                orch = HiveOrchestrator(state=s, repo_root=path)
                results = await orch.run_cycle()
                return {"results": results, "count": len(results)}
        return {"error": "no project found"}

    # --- Autonomous Loop ---

    @app.get("/autonomous/status")
    async def autonomous_status() -> dict:
        """Status of the autonomous loop."""
        import json as _json
        status_file = config.STATE_DIR / "autonomous_status.json"
        if status_file.exists():
            return _json.loads(status_file.read_text())
        return {"running": False}

    @app.post("/autonomous/stop")
    async def autonomous_stop() -> dict:
        """Create kill switch file to stop autonomous loop."""
        from datetime import datetime, timezone
        (config.STATE_DIR / "AUTONOMOUS_STOP").write_text(
            datetime.now(timezone.utc).isoformat()
        )
        return {"status": "stop_requested"}

    @app.post("/autonomous/start")
    async def autonomous_start() -> dict:
        """Remove kill switch file to allow autonomous loop."""
        stop_file = config.STATE_DIR / "AUTONOMOUS_STOP"
        if stop_file.exists():
            stop_file.unlink()
        return {"status": "start_allowed"}

    @app.get("/autonomous/cycles")
    async def autonomous_cycles(n: int = 20, project: str = "") -> dict:
        """Read recent autonomous cycle results."""
        import json as _json
        s = ds.resolve_state_for_query(project)
        cycle_path = s.state_dir / "autonomous_cycles.jsonl"
        if not cycle_path.exists():
            return {"cycles": [], "count": 0}
        lines = cycle_path.read_text().strip().split("\n")
        cycles = [_json.loads(l) for l in lines[-n:] if l.strip()]
        return {"cycles": cycles, "count": len(cycles)}

    @app.get("/autonomous/dead_letters")
    async def autonomous_dead_letters(project: str = "") -> dict:
        """Read dead letter queue (specs that failed)."""
        import json as _json
        s = ds.resolve_state_for_query(project)
        dl_path = s.state_dir / "dead_letter_specs.jsonl"
        if not dl_path.exists():
            return {"dead_letters": [], "count": 0}
        lines = dl_path.read_text().strip().split("\n")
        entries = [_json.loads(l) for l in lines if l.strip()]
        return {"dead_letters": entries[-50:], "count": len(entries)}

    # --- Autonomous GRPO Bridge ---

    @app.post("/autonomous/signal")
    async def autonomous_signal(body: dict) -> dict:
        """Inject synthetic interactions from autonomous loop and trigger GRPO.

        Body:
            project: str           - project ID
            interactions: list     - list of Interaction-like dicts
            trigger_grpo: bool     - if True, run GRPO after injecting (default True)

        This is the GRPO bridge: converts autonomous worker outcomes into
        GRPO training signals. Without this endpoint, autonomous mode has
        zero learning.
        """
        from datetime import datetime, timezone
        from models import Interaction

        project = body.get("project", "")
        raw_interactions = body.get("interactions", [])
        trigger_grpo = body.get("trigger_grpo", True)

        if not project or not raw_interactions:
            return {"error": "project and interactions required", "injected": 0}

        # Resolve project state
        matched = config.match_project(project, ds.registry)
        if not matched:
            for path in ds.registry:
                if config.project_id(path) == project:
                    matched = path
                    break
        if not matched:
            return {"error": f"project {project} not found", "injected": 0}

        state, grpo, interactions, pid, _is_proj = ds.resolve_project(matched)

        # Create a synthetic session ID for autonomous interactions
        session_id = f"autonomous-{pid}"
        if session_id not in interactions:
            interactions[session_id] = []

        # Inject synthetic Interaction objects
        injected = 0
        for raw in raw_interactions:
            try:
                inter = Interaction(
                    turn=raw.get("turn", 0),
                    user_prompt=raw.get("user_prompt", ""),
                    turn_ts=raw.get("turn_ts", datetime.now(timezone.utc).isoformat()),
                    source_system="autonomous",
                    response_quality=raw.get("response_quality"),
                    user_correction=raw.get("user_correction", False),
                    task_completed=raw.get("task_completed", False),
                    insights_adopted=raw.get("insights_adopted", []),
                    insights_dismissed=raw.get("insights_dismissed", []),
                )
                interactions[session_id].append(inter)
                injected += 1
            except Exception as e:
                logger.warning("Failed to create synthetic interaction: %s", e)

        # Trim rolling window
        ROLLING_WINDOW = 60
        for s_list in interactions.values():
            if len(s_list) > ROLLING_WINDOW:
                del s_list[:len(s_list) - ROLLING_WINDOW]

        # Trigger GRPO if requested
        grpo_results = {}
        if trigger_grpo and injected > 0:
            event_log = state.state_dir / "event_log.jsonl"

            # Merge all interactions (same logic as daemon_hooks.py:228-238)
            session_lists = [s_list for s_list in interactions.values() if s_list]
            if session_lists:
                session_lists.sort(
                    key=lambda sl: sl[-1].turn_ts if sl and sl[-1].turn_ts else "",
                    reverse=True,
                )
                all_ints: list = []
                for idx, sess in enumerate(session_lists):
                    weight = 2 if idx == 0 else 1
                    all_ints.extend(sess * weight)
            else:
                all_ints = []

            from daemon_hooks import log_event

            # Per-mode GRPO tuning
            for mode in config.MODES:
                before = state.load_sos(mode)
                await grpo.tune_async(mode, all_ints)
                after = state.load_sos(mode)
                evaluator_val = after.orbit[-1] if after.orbit else 0.0
                changed = before.weights != after.weights
                grpo_results[mode] = {
                    "evaluator": evaluator_val,
                    "convergence_gap": after.convergence_gap,
                    "weights_changed": changed,
                    "iteration": after.iteration,
                }
                log_event(event_log, "autonomous_grpo_result", {
                    "mode": mode,
                    "project": pid,
                    "iteration": after.iteration,
                    "evaluator": evaluator_val,
                    "convergence_gap": after.convergence_gap,
                    "weights_changed": changed,
                    "source": "autonomous_signal",
                })

            # Meta-GRPO
            from meta_grpo import MetaGRPO
            meta = MetaGRPO(state_manager=state)
            meta_stats: dict[str, dict] = {}
            for mode in config.MODES:
                sos = state.load_sos(mode)
                meta_stats[mode] = {
                    "adopted": 0.0, "dismissed": 0.0, "origin_credit": 0.0,
                    "convergence_gap": sos.convergence_gap,
                    "diversity_index": getattr(sos, 'diversity_index', 0.5),
                    "deliveries": 0,
                    "offspring_roi": 0.0,
                }
            for i in all_ints:
                for a in i.insights_adopted:
                    dm = a.get("mode", "")
                    if dm in meta_stats:
                        meta_stats[dm]["adopted"] += 1.0
                for d in i.insights_dismissed:
                    dm = d.get("mode", "")
                    if dm in meta_stats:
                        meta_stats[dm]["dismissed"] += 1.0

            meta_weights = meta.tune(meta_stats)
            log_event(event_log, "autonomous_meta_grpo_result", {
                "project": pid, "meta_weights": meta_weights,
            })
            grpo_results["_meta"] = meta_weights

        from daemon_hooks import log_event as _log
        _log(state.state_dir / "event_log.jsonl", "autonomous_signal_injected", {
            "project": pid,
            "injected": injected,
            "trigger_grpo": trigger_grpo,
        })

        return {
            "injected": injected,
            "grpo_triggered": trigger_grpo and injected > 0,
            "grpo_results": grpo_results,
        }

    # --- Research Loop ---

    @app.get("/research/status")
    async def research_status(project: str = "") -> dict:
        """Status of the research loop."""
        import json as _json
        s = ds.resolve_state_for_query(project)
        cycle_path = s.state_dir / "research_cycles.jsonl"
        if not cycle_path.exists():
            return {"running": False, "cycles": 0}
        lines = cycle_path.read_text().strip().split("\n")
        cycles = [_json.loads(l) for l in lines if l.strip()]
        return {
            "running": len(cycles) > 0,
            "total_cycles": len(cycles),
            "last_cycle": cycles[-1] if cycles else None,
        }

    @app.get("/research/cycles")
    async def research_cycles(n: int = 20, project: str = "") -> dict:
        """Read recent research cycle results."""
        import json as _json
        s = ds.resolve_state_for_query(project)
        cycle_path = s.state_dir / "research_cycles.jsonl"
        if not cycle_path.exists():
            return {"cycles": [], "count": 0}
        lines = cycle_path.read_text().strip().split("\n")
        cycles = [_json.loads(l) for l in lines[-n:] if l.strip()]
        return {"cycles": cycles, "count": len(cycles)}

    @app.get("/research/gaps")
    async def research_gaps(project: str = "") -> dict:
        """Read current knowledge gap status."""
        import json as _json
        from pathlib import Path as _Path
        matched = config.match_project(project, ds.registry) if project else None
        if matched:
            gap_path = _Path(matched) / ".research" / "gap_tracker.json"
        else:
            gap_path = _Path.home() / "projects" / "biotech-labs" / ".research" / "gap_tracker.json"
        if not gap_path.exists():
            return {"gaps": [], "count": 0, "note": "gap tracker not initialized"}
        gaps = _json.loads(gap_path.read_text())
        return {
            "gaps": gaps,
            "count": len(gaps),
            "researched": sum(1 for g in gaps if g.get("documents_produced", 0) > 0),
            "remaining": sum(1 for g in gaps if g.get("documents_produced", 0) == 0),
        }

    # --- Research B/C Tiers ---

    @app.get("/research/harvester/status")
    async def research_harvester_status(project: str = "") -> dict:
        """B-mode (Scout) status."""
        import json as _json
        from pathlib import Path as _Path
        matched = config.match_project(project, ds.registry) if project else None
        project_path = _Path(matched) if matched else _Path.home() / "projects" / "biotech-labs"
        cycle_path = project_path / ".research" / "research_cycles_b.jsonl"
        inbox_dir = project_path / ".research" / "inbox" / "b"

        cycles = []
        if cycle_path.exists():
            for line in cycle_path.read_text().strip().split("\n"):
                if line.strip():
                    try:
                        cycles.append(_json.loads(line))
                    except _json.JSONDecodeError:
                        pass

        inbox_count = sum(
            sum(1 for _ in open(f))
            for f in inbox_dir.glob("*.jsonl") if not f.name.startswith(".tmp-")
        ) if inbox_dir.exists() else 0

        pid_file = config.STATE_DIR / "research_b.pid"
        running = False
        pid = None
        if pid_file.exists():
            import os
            pid = int(pid_file.read_text().strip())
            try:
                os.kill(pid, 0)
                running = True
            except OSError:
                pass

        return {
            "tier": "B-mode (Scout)",
            "running": running,
            "pid": pid,
            "total_cycles": len(cycles),
            "last_cycle": cycles[-1] if cycles else None,
            "inbox_items": inbox_count,
        }

    @app.get("/research/synthesizer/status")
    async def research_synthesizer_status(project: str = "") -> dict:
        """C-mode (Synthesizer) status."""
        import json as _json
        from pathlib import Path as _Path
        matched = config.match_project(project, ds.registry) if project else None
        project_path = _Path(matched) if matched else _Path.home() / "projects" / "biotech-labs"
        cycle_path = project_path / ".research" / "research_cycles_c.jsonl"
        synthesis_dir = project_path / ".research" / "synthesis"

        cycles = []
        if cycle_path.exists():
            for line in cycle_path.read_text().strip().split("\n"):
                if line.strip():
                    try:
                        cycles.append(_json.loads(line))
                    except _json.JSONDecodeError:
                        pass

        synthesis_count = sum(1 for _ in synthesis_dir.rglob("*.md")) if synthesis_dir.exists() else 0

        pid_file = config.STATE_DIR / "research_c.pid"
        running = False
        pid = None
        if pid_file.exists():
            import os
            pid = int(pid_file.read_text().strip())
            try:
                os.kill(pid, 0)
                running = True
            except OSError:
                pass

        return {
            "tier": "C-mode (Synthesizer)",
            "running": running,
            "pid": pid,
            "total_cycles": len(cycles),
            "last_cycle": cycles[-1] if cycles else None,
            "synthesis_docs": synthesis_count,
        }

    @app.get("/research/inbox/stats")
    async def research_inbox_stats(project: str = "") -> dict:
        """Inbox statistics across B and C tiers."""
        import json as _json
        from pathlib import Path as _Path
        matched = config.match_project(project, ds.registry) if project else None
        project_path = _Path(matched) if matched else _Path.home() / "projects" / "biotech-labs"
        inbox_dir = project_path / ".research" / "inbox" / "b"
        consumed_path = project_path / ".research" / "inbox" / "c" / "consumed_index.json"

        # Count inbox items by source
        total = 0
        by_source: dict[str, int] = {}
        if inbox_dir.exists():
            for f in sorted(inbox_dir.glob("*.jsonl")):
                if f.name.startswith(".tmp-"):
                    continue
                for line in open(f):
                    try:
                        item = _json.loads(line.strip())
                        total += 1
                        src = item.get("source", "unknown")
                        by_source[src] = by_source.get(src, 0) + 1
                    except _json.JSONDecodeError:
                        pass

        consumed_count = 0
        if consumed_path.exists():
            try:
                data = _json.loads(consumed_path.read_text())
                consumed_count = len(data.get("consumed_ids", {}))
            except (_json.JSONDecodeError, OSError):
                pass

        return {
            "total_items": total,
            "consumed": consumed_count,
            "pending": total - consumed_count,
            "by_source": by_source,
            "jsonl_files": len(list(inbox_dir.glob("*.jsonl"))) if inbox_dir.exists() else 0,
        }

    # --- Thinking Block Archive ---

    def _allowed_project_slugs(project: str) -> tuple[set[str] | None, str | None]:
        """Resolve the set of Claude-Code project directory slugs this query may read.

        Returns (allowed_slugs, error).
        - If project is given: resolve to a single registered Sentinel project path,
          return {slug} for that one path. Unknown project => error.
        - If project is empty: return slugs for ALL registered Sentinel projects.
          Never returns None for allowed_slugs on success — an empty set means
          no registered projects exist yet (caller should return an empty result).

        Claude Code stores transcripts in ~/.claude/projects/{slug}/*.jsonl where
        slug is the absolute project path with '/' replaced by '-'. (OT P0-1)
        """
        registry = config.load_registry_validated()
        if project:
            matched = config.match_project(project, registry)
            if not matched:
                return set(), f"Unknown project '{project}'. Must match a registered Sentinel project path, id, or basename."
            return {matched.replace("/", "-")}, None
        # No project specified: restrict to registered projects only, never
        # scan arbitrary ~/.claude/projects entries (prevents cross-project leak).
        return {p.replace("/", "-") for p in registry}, None

    def _allowed_project_paths(project: str) -> tuple[set[str] | None, str | None]:
        """Resolve registered project paths for providers keyed by cwd."""
        registry = config.load_registry_validated()
        if project:
            matched = config.match_project(project, registry)
            if not matched:
                return set(), f"Unknown project '{project}'. Must match a registered Sentinel project path, id, or basename."
            return {matched}, None
        return set(registry), None

    def _scan_codex_history_blocks(project: str, min_length: int) -> dict:
        """Collect Codex assistant/reasoning text for registered projects."""
        from conversation_rag import CodexHistoryProvider

        allowed_paths, err = _allowed_project_paths(project)
        if err:
            return {
                "blocks": [], "total_blocks": 0, "total_chars": 0,
                "sessions_scanned": 0, "scoped_to_projects": 0,
                "source": "codex_history_provider",
                "error": err,
            }
        if not allowed_paths:
            return {
                "blocks": [], "total_blocks": 0, "total_chars": 0,
                "sessions_scanned": 0, "scoped_to_projects": 0,
                "source": "codex_history_provider",
                "note": "no registered Sentinel projects",
            }

        provider = CodexHistoryProvider()
        resolved_projects = {
            path: str(Path(path).resolve())
            for path in allowed_paths
        }
        blocks: list[dict] = []
        sessions_scanned = 0

        for project_path, resolved_project in resolved_projects.items():
            project_id = config.project_id(project_path)
            for session_id, jsonl in provider.iter_sessions_for_cwd(project_path):
                sessions_scanned += 1
                try:
                    for ev in provider.load_events(jsonl):
                        ev_cwd = ev.get("cwd") if isinstance(ev, dict) else ""
                        if not isinstance(ev_cwd, str) or not ev_cwd:
                            continue
                        try:
                            if str(Path(ev_cwd).resolve()) != resolved_project:
                                continue
                        except OSError:
                            continue

                        role = ev.get("role") or ev.get("type")
                        if role not in {"assistant", "reasoning"}:
                            continue
                        text = ev.get("text") or ev.get("content") or ""
                        if not isinstance(text, str) or len(text) < min_length:
                            continue
                        kind = "reasoning_summary" if role == "reasoning" else "assistant_output"
                        blocks.append({
                            "text": text,
                            "length": len(text),
                            "session": str(session_id)[:12],
                            "session_id": str(session_id),
                            "project_id": project_id,
                            "project": Path(project_path).name,
                            "project_path": project_path,
                            "kind": kind,
                            "timestamp": ev.get("timestamp"),
                            "source": "codex_history_provider",
                        })
                except Exception:
                    pass

        blocks.sort(key=lambda b: b["length"], reverse=True)
        total_chars = sum(b["length"] for b in blocks)
        return {
            "blocks": blocks,
            "total_blocks": len(blocks),
            "total_chars": total_chars,
            "sessions_scanned": sessions_scanned,
            "scoped_to_projects": len(allowed_paths),
            "source": "codex_history_provider",
        }

    @app.get("/thinking/blocks")
    async def thinking_blocks(project: str = "", n: int = 50, min_length: int = 100) -> dict:
        """Read thinking blocks from Sentinel-registered project JSONLs on disk.

        Scoped to registered Sentinel projects only. If `project` is given,
        restricts to that single project. (OT P0-1: was leaking across all
        ~/.claude/projects entries.)

        Runs in a thread pool to avoid blocking the async event loop.

        Under SENTINEL_HARNESS=codex this endpoint reads the Codex history
        provider. Codex does not expose Claude `thinking` blocks, so the
        returned blocks are assistant outputs or reasoning summaries.
        """
        import asyncio

        if config.HARNESS == "codex":
            result = await asyncio.to_thread(_scan_codex_history_blocks, project, min_length)
            result["blocks"] = result["blocks"][:n]
            result["returned"] = min(n, result["total_blocks"])
            return result

        allowed, err = _allowed_project_slugs(project)
        if err:
            return {"blocks": [], "total_blocks": 0, "total_chars": 0,
                    "sessions_scanned": 0, "returned": 0, "error": err}
        if not allowed:
            return {"blocks": [], "total_blocks": 0, "total_chars": 0,
                    "sessions_scanned": 0, "returned": 0,
                    "note": "no registered Sentinel projects"}

        def _scan_blocks():
            import json as _json

            blocks: list[dict] = []
            sessions_scanned = 0

            projects_dir = config.CLAUDE_HISTORY_DIR
            for jsonl in projects_dir.rglob("*.jsonl"):
                if "subagent" in str(jsonl):
                    continue
                # OT P0-1: only scan JSONLs inside a registered Sentinel project slug
                if jsonl.parent.name not in allowed:
                    continue
                sessions_scanned += 1
                try:
                    for line in jsonl.read_text().strip().split("\n")[-50:]:
                        entry = _json.loads(line)
                        if entry.get("type") != "assistant":
                            continue
                        for block in entry.get("message", {}).get("content", []):
                            if isinstance(block, dict) and block.get("type") == "thinking":
                                text = block.get("thinking", "")
                                if text and len(text) >= min_length:
                                    blocks.append({
                                        "text": text,
                                        "length": len(text),
                                        "session": jsonl.stem[:12],
                                        "project_dir": jsonl.parent.name[:40],
                                    })
                except Exception:
                    pass

            blocks.sort(key=lambda b: b["length"], reverse=True)
            total_chars = sum(b["length"] for b in blocks)

            return {
                "blocks": blocks[:n],
                "total_blocks": len(blocks),
                "total_chars": total_chars,
                "sessions_scanned": sessions_scanned,
                "returned": min(n, len(blocks)),
                "scoped_to_projects": len(allowed),
            }

        return await asyncio.to_thread(_scan_blocks)

    @app.get("/thinking/stats")
    async def thinking_stats(project: str = "") -> dict:
        """Summary stats of thinking blocks across Sentinel-registered projects.

        Scoped to registered Sentinel projects only. If `project` is given,
        restricts to that single project. (OT P0-1: was leaking stats from
        arbitrary ~/.claude/projects entries.)

        Runs in a thread pool to avoid blocking the async event loop.

        Under SENTINEL_HARNESS=codex this endpoint reads the Codex history
        provider and reports assistant-output/reasoning-summary counts.
        """
        import asyncio

        if config.HARNESS == "codex":
            result = await asyncio.to_thread(_scan_codex_history_blocks, project, 10)
            by_project: dict[str, dict] = {}
            for block in result["blocks"]:
                project_id = block["project_id"]
                stats = by_project.setdefault(project_id, {"sessions": 0, "blocks": 0, "chars": 0})
                stats["blocks"] += 1
                stats["chars"] += block["length"]
            seen_sessions: dict[str, set[str]] = {pid: set() for pid in by_project}
            for block in result["blocks"]:
                seen_sessions.setdefault(block["project_id"], set()).add(block["session_id"])
            for pid, sessions in seen_sessions.items():
                by_project[pid]["sessions"] = len(sessions)
            return {
                "total_chars": result["total_chars"],
                "total_blocks": result["total_blocks"],
                "projects_with_thinking": len(by_project),
                "by_project": dict(sorted(by_project.items(), key=lambda x: x[1]["chars"], reverse=True)[:20]),
                "scoped_to_projects": result["scoped_to_projects"],
                "source": "codex_history_provider",
                **({"error": result["error"]} if "error" in result else {}),
                **({"note": result["note"]} if "note" in result else {}),
            }

        allowed, err = _allowed_project_slugs(project)
        if err:
            return {"total_chars": 0, "total_blocks": 0,
                    "projects_with_thinking": 0, "by_project": {}, "error": err}
        if not allowed:
            return {"total_chars": 0, "total_blocks": 0,
                    "projects_with_thinking": 0, "by_project": {},
                    "note": "no registered Sentinel projects"}

        def _scan_stats():
            import json as _json

            by_project: dict[str, dict] = {}
            projects_dir = config.CLAUDE_HISTORY_DIR

            for jsonl in projects_dir.rglob("*.jsonl"):
                if "subagent" in str(jsonl):
                    continue
                # OT P0-1: scope to registered project slugs only
                if jsonl.parent.name not in allowed:
                    continue
                project_name = jsonl.parent.name[:50]
                if project_name not in by_project:
                    by_project[project_name] = {"sessions": 0, "blocks": 0, "chars": 0}
                by_project[project_name]["sessions"] += 1
                try:
                    for line in jsonl.read_text().strip().split("\n"):
                        entry = _json.loads(line)
                        if entry.get("type") != "assistant":
                            continue
                        for block in entry.get("message", {}).get("content", []):
                            if isinstance(block, dict) and block.get("type") == "thinking":
                                text = block.get("thinking", "")
                                if text and len(text) > 10:
                                    by_project[project_name]["blocks"] += 1
                                    by_project[project_name]["chars"] += len(text)
                except Exception:
                    pass

            with_thinking = {k: v for k, v in by_project.items() if v["blocks"] > 0}
            total_chars = sum(v["chars"] for v in with_thinking.values())
            total_blocks = sum(v["blocks"] for v in with_thinking.values())

            return {
                "total_chars": total_chars,
                "total_blocks": total_blocks,
                "projects_with_thinking": len(with_thinking),
                "by_project": dict(sorted(with_thinking.items(), key=lambda x: x[1]["chars"], reverse=True)[:20]),
                "scoped_to_projects": len(allowed),
            }

        return await asyncio.to_thread(_scan_stats)

    # --- Thinking Proxy Integration ---

    @app.get("/thinking/proxy")
    async def thinking_proxy_blocks(project: str = "", n: int = 20) -> dict:
        """Read thinking blocks captured by the proxy (per-project `captured.jsonl`).

        OT P1-1 fix: was reading a nonexistent global path. Proxy captures are
        written by daemon_hooks.hook_thinking_capture to each project's
        {state_dir}/thinking_blocks/captured.jsonl. If `project` is given,
        read that project's file; otherwise aggregate across registered projects.
        """
        import json as _json

        registry = config.load_registry_validated()
        if project:
            matched = config.match_project(project, registry)
            if not matched:
                return {"blocks": [], "count": 0,
                        "error": f"Unknown project '{project}'"}
            paths = [config.project_state_dir(matched) / "thinking_blocks" / "captured.jsonl"]
        else:
            paths = [config.project_state_dir(p) / "thinking_blocks" / "captured.jsonl"
                     for p in registry]

        blocks: list[dict] = []
        for proxy_log in paths:
            if not proxy_log.exists():
                continue
            try:
                for line in proxy_log.read_text().strip().split("\n"):
                    if line.strip():
                        blocks.append(_json.loads(line))
            except Exception:
                continue
        # Sort by timestamp descending if available, keep last n
        blocks.sort(key=lambda b: b.get("ts", ""), reverse=True)
        blocks = blocks[:n]
        return {"blocks": blocks, "count": len(blocks),
                "scoped_to_projects": len(paths)}

    # --- Pattern Transfer (cross-project learning) ---

    @app.get("/patterns/extract")
    async def extract_patterns_endpoint(project: str = "") -> dict:
        from pattern_transfer import extract_patterns
        s = ds.resolve_state_for_query(project)
        pid = next((config.project_id(p) for p in ds.registry if ds.project_states.get(p) == s), "global")
        patterns = extract_patterns(s, pid)
        return {"patterns": [p.to_dict() for p in patterns], "count": len(patterns)}

    @app.post("/patterns/seed")
    async def seed_patterns_endpoint(body: dict) -> dict:
        from pattern_transfer import extract_patterns, seed_patterns
        source = body.get("source", "")
        target = body.get("target", "")
        source_path = config.match_project(source, ds.registry)
        target_path = config.match_project(target, ds.registry)
        if not source_path or not target_path:
            return {"error": "Unknown source or target project"}
        source_state = ds.project_states.get(source_path) or ds.get_or_create_project(source_path)[0]
        target_state = ds.project_states.get(target_path) or ds.get_or_create_project(target_path)[0]
        patterns = extract_patterns(source_state, config.project_id(source_path))
        seeded = seed_patterns(patterns, target_state, config.project_id(target_path))
        return {"seeded": seeded, "patterns": len(patterns), "source": source, "target": target}

    @app.post("/patterns/validate")
    async def validate_patterns_endpoint(project: str = "") -> dict:
        from pattern_transfer import validate_transferred_patterns
        s = ds.resolve_state_for_query(project)
        pid = next((config.project_id(p) for p in ds.registry if ds.project_states.get(p) == s), "global")
        results = validate_transferred_patterns(s, pid)
        return {"validations": results, "count": len(results)}

    # --- Intent Trajectory (innov1) ---

    @app.get("/intent_trajectory")
    async def get_trajectory(project: str = "", n: int = 10) -> dict:
        from intent_trajectory import IntentTrajectory
        s = ds.resolve_state_for_query(project)
        it = IntentTrajectory(state=s)
        trajectory = it.get_trajectory(n)
        drift = it.compute_drift()
        return {"trajectory": trajectory, "drift": drift}

    # --- Cognitive Load (innov2) ---

    @app.get("/cognitive_load")
    async def get_load(project: str = "") -> dict:
        from cognitive_load import compute_cognitive_load, load_to_quality_estimate
        s = ds.resolve_state_for_query(project)
        ctx = s.read_context()
        load = compute_cognitive_load(ctx.get("recent_tools", []), s._turn_count)
        est_quality = load_to_quality_estimate(load)
        return {
            "load": round(load, 4),
            "estimated_quality": round(est_quality, 4),
            "cliff_zone": load >= 0.7,
            "turn": s._turn_count,
        }

    # --- Metabolism (innov3) ---

    @app.get("/metabolism")
    async def get_metabolism(project: str = "") -> dict:
        from injection_metabolism import compute_metabolic_state
        s = ds.resolve_state_for_query(project)
        interactions_list = []
        for path in ds.registry:
            if s == ds.project_states.get(path):
                for sess in ds.project_interactions.get(path, {}).values():
                    interactions_list.extend(sess)
                break
        return compute_metabolic_state(s, interactions_list)

    # --- PID Governor (innov4) ---

    @app.get("/pid_governor")
    async def get_pid_state(project: str = "") -> dict:
        from pid_governor import InjectionPIDGovernor
        s = ds.resolve_state_for_query(project)
        gov = InjectionPIDGovernor.load(s.state_dir / "pid_governor.json")
        return gov.to_dict()

    # --- Reputations (innov6) ---

    @app.get("/reputations")
    async def get_reputations(project: str = "") -> dict:
        from vickrey_auction import load_reputations
        s = ds.resolve_state_for_query(project)
        return {"reputations": load_reputations(s.state_dir)}

    # --- Sleep Status (innov7) ---

    @app.get("/sleep_status")
    async def sleep_status(project: str = "") -> dict:
        s = ds.resolve_state_for_query(project)
        interval = config.SLEEP_CYCLE_INTERVAL
        duration = config.SLEEP_DURATION
        turn = s._turn_count
        in_sleep = turn > 0 and turn % interval < duration
        next_sleep = interval - (turn % interval) if turn % interval >= duration else 0
        return {
            "in_sleep": in_sleep, "turn": turn,
            "next_sleep_in": next_sleep, "interval": interval, "duration": duration,
        }

    @app.post("/sleep_now")
    async def force_sleep(project: str = "") -> dict:
        """Manually trigger a sleep cycle."""
        from sleep_cycle import run_sleep_cycle
        s = ds.resolve_state_for_query(project)
        return run_sleep_cycle(s)

    # --- Mode Health ---

    @app.get("/mode_health")
    async def get_mode_health(project: str = "") -> dict:
        """Per-mode health metrics + self-correction suggestions."""
        from mode_health import ModeHealthTracker
        s = ds.resolve_state_for_query(project)
        tracker = ModeHealthTracker(state_dir=s.state_dir)
        health = tracker.compute_all()
        corrections = tracker.suggest_corrections(health)
        return {"health": health, "corrections": corrections, "mode_count": len(health)}

    # --- Genealogy ROI ---

    @app.get("/genealogy/roi")
    async def get_genealogy_roi(project: str = "") -> dict:
        """Per-mode genealogy ROI — which modes originate high-value ideas.

        Traces origin_mode chains in delivery receipts + stale pileup.
        Modes that originate ideas adopted through other modes have high ROI.
        """
        s = ds.resolve_state_for_query(project)
        from state_metrics import compute_genealogy_roi
        roi = compute_genealogy_roi(s)

        ranked = sorted(roi.items(), key=lambda x: x[1].get("roi", 0), reverse=True)

        return {
            "modes": dict(ranked),
            "top_originator": ranked[0][0] if ranked else "",
            "top_roi": ranked[0][1].get("roi", 0) if ranked else 0,
        }

    # --- Reconciliation ---

    @app.post("/reconcile")
    async def reconcile_injections(project: str = "") -> dict:
        """Manually trigger stale injection reconciliation."""
        s = ds.resolve_state_for_query(project)
        count = s.reconcile_implemented_injections()
        remaining = len(s.read_pending_injections())
        return {"reconciled": count, "remaining": remaining}

    # --- Genealogy ---

    @app.get("/genealogy")
    async def injection_genealogy(project: str = "", depth: int = 10) -> dict:
        """Build injection genealogy tree from delivery receipts."""
        s = ds.resolve_state_for_query(project)
        deliveries = s.read_injection_deliveries(n=500)

        by_id: dict[str, dict] = {}
        children: dict[str, list[str]] = {}
        roots: list[str] = []

        for d in deliveries:
            iid = d.get("insight_id", "")
            if not iid:
                continue
            by_id[iid] = {
                "insight_id": iid,
                "mode": d.get("mode", ""),
                "origin_mode": d.get("origin_mode", d.get("mode", "")),
                "parent_id": d.get("parent_id", ""),
                "turn": d.get("turn", 0),
                "confidence": d.get("confidence", 0),
                "text_preview": d.get("text", "")[:80],
            }
            parent = d.get("parent_id", "")
            if parent and parent in by_id:
                children.setdefault(parent, []).append(iid)
            elif not parent:
                roots.append(iid)

        def _build_tree(node_id: str, current_depth: int = 0) -> dict:
            node = by_id.get(node_id, {"insight_id": node_id})
            result = {**node, "children": []}
            if current_depth < depth:
                for child_id in children.get(node_id, []):
                    result["children"].append(_build_tree(child_id, current_depth + 1))
            return result

        trees = [_build_tree(r) for r in roots[-20:]]

        max_depth = 0
        def _measure_depth(tree, d=0):
            nonlocal max_depth
            max_depth = max(max_depth, d)
            for child in tree.get("children", []):
                _measure_depth(child, d + 1)
        for t in trees:
            _measure_depth(t)

        return {
            "trees": trees,
            "total_deliveries": len(deliveries),
            "root_count": len(roots),
            "max_depth": max_depth,
        }

    # --- SNR ---

    @app.get("/snr/{mode}")
    async def get_mode_snr(mode: str, project: str = "") -> dict:
        """Signal-to-noise ratio for a mode's event consumption."""
        s = ds.resolve_state_for_query(project)
        from state_metrics import compute_mode_snr
        snr = compute_mode_snr(s, mode)
        return {"mode": mode, "snr": round(snr, 4)}

    # Note: /grpo/heartbeat and /grpo/tipping are in daemon_api.py (registered
    # before /grpo/{mode} to avoid path parameter shadowing)

    # --- Cross-Mode Meta-SOS ---

    @app.post("/meta_grpo/tune")
    async def tune_meta_grpo(project: str = "") -> dict:
        s = ds.resolve_state_for_query(project)
        meta = MetaGRPO(state_manager=s)
        mode_stats: dict[str, dict] = {}
        for mode in config.MODES:
            entries = s.read_context_library(mode)
            adopted = sum(1 for e in entries if "adopted" in e.tags)
            dismissed = sum(1 for e in entries if "dismissed" in e.tags)
            mode_stats[mode] = {
                "adopted": adopted,
                "dismissed": dismissed,
                "total": len(entries),
            }
        weights = meta.tune(mode_stats)
        return {
            "meta_weights": weights,
            "mode_stats": mode_stats,
            "orbit": meta.load_meta_orbit(),
        }

    @app.get("/meta_grpo")
    async def get_meta_grpo(project: str = "") -> dict:
        s = ds.resolve_state_for_query(project)
        meta = MetaGRPO(state_manager=s)
        return {
            "meta_weights": meta.load_meta_weights(),
            "orbit": meta.load_meta_orbit(),
            "modes": config.MODES,
        }

    @app.get("/meta_grpo/interference")
    async def check_interference(project: str = "") -> dict:
        s = ds.resolve_state_for_query(project)
        meta = MetaGRPO(state_manager=s)
        events = s.read_recent_events(n=50, event_types=["injection_delivered"])
        interferences = meta.detect_interference(events)
        return {
            "interferences": interferences,
            "count": len(interferences),
        }

    # --- Weight Ecosystem (Novelty 7F) ---

    @app.get("/weights/ecosystem")
    async def weight_ecosystem(project: str = "") -> dict:
        """All GRPO weight dimensions co-evolving (Novelty 7F)."""
        s = ds.resolve_state_for_query(project)
        all_weights = {}
        for mode in config.MODES:
            sos = s.load_sos(mode)
            if sos.weights:
                all_weights[mode] = {
                    "weights": sos.weights,
                    "iteration": sos.iteration,
                    "convergence_gap": sos.convergence_gap,
                }
        # ForgeStream meta weights
        try:
            from forgestream_meta_grpo import get_meta_grpo_state
            all_weights["forgestream_meta"] = get_meta_grpo_state(s)
        except Exception:
            pass
        return {"modes": all_weights}

    # --- Rapport Health (Novelty 5) ---

    @app.get("/rapport/dashboard")
    async def rapport_dashboard(project: str = "") -> dict:
        """Rapport health dashboard data for D3 visualization."""
        s = ds.resolve_state_for_query(project)
        try:
            from rapport_store import RapportStore
            store = RapportStore(s.state_dir)
            return store.get_trend(n_meetings=20)
        except Exception:
            return {"error": "rapport_store_unavailable"}

    # --- Dashboard ---

    from fastapi.staticfiles import StaticFiles
    dashboard_dir = config.SENTINEL_HOME / "dashboard" / "static"
    if dashboard_dir.exists():
        app.mount("/dashboard/static", StaticFiles(directory=str(dashboard_dir)), name="dashboard-static")

        @app.get("/dashboard")
        async def dashboard():
            from fastapi.responses import FileResponse
            return FileResponse(str(dashboard_dir / "index.html"))
