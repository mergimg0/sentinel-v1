"""Sentinel Daemon -- FastAPI server on localhost:9100.

Receives hook events from the working terminal, routes to per-project
state directories, manages injections, and runs per-project GRPO.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import signal
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

import config
from autoresearch import AutoResearchLoop
from background_lease import LeaseGuard, make_backend
from coordination_dag import CoordinationDAG
from daemon_state import DaemonState
from daemon_hooks import register_hook_routes, log_event
from daemon_api import register_api_routes
from meta_autoresearch import MetaAutoResearch

# Re-export request/response models for backward compatibility
# (tests and mode terminals import from daemon)
from models import (  # noqa: F401
    UserPromptRequest, PreToolRequest, PostToolRequest, StopRequest,
    InjectRequest, AdoptRequest, DismissRequest, HookResponse, InjectResponse,
)

logger = logging.getLogger("sentinel")

# Phase 2: ensure the sentinel logger emits to stderr so the harness/state/port
# startup log line is visible alongside uvicorn's own logging. uvicorn does
# not configure non-uvicorn loggers; without this, sentinel.* calls are
# swallowed unless the deployer wires up a handler.
if not logger.handlers and not logging.getLogger().handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"
    ))
    logger.addHandler(_h)
    logger.setLevel(logging.INFO)


def _daemon_owned_units() -> list[str]:
    units: list[str] = []
    if config.HARNESS == "claude" and config.AUTORESEARCH_ENABLED:
        units.extend(["autoresearch.scheduler", "meta_autoresearch.scheduler"])
    if config.HARNESS == "claude" and config.FORGESTREAM_BRIDGE_ENABLED:
        units.append("forgestream.bridge")
    if config.HISTORY_AUTO_INGEST:
        units.append("history.global_ingester")
    if config.AUTO_CONSUME:
        units.append("autonomous_batch.executor")
    if (
        config.HARNESS == "claude"
        and os.environ.get("SENTINEL_ML_OWNERSHIP_ENABLED", "false").lower() in ("true", "1", "yes")
    ):
        units.extend(["meta_grpo.reducer", "meta_weight.promoter"])
    return units


def _env_enabled(name: str, default: str = "false") -> bool:
    return os.environ.get(name, default).lower() in ("true", "1", "yes")


async def _lease_heartbeat_loop(units: list[str]) -> None:
    if not units:
        return
    interval = max(15, int(os.environ.get("SENTINEL_LEASE_HEARTBEAT_SECONDS", "60")))
    backend = make_backend()
    leases = {}
    while True:
        try:
            for unit_id in units:
                lease = leases.get(unit_id)
                heartbeat_ok = False
                if lease is not None and lease.acquired:
                    heartbeat_ok = await asyncio.to_thread(backend.heartbeat, lease)
                if heartbeat_ok:
                    continue
                lease = await asyncio.to_thread(
                    backend.acquire,
                    unit_id,
                    "daemon ownership heartbeat",
                    {
                        "harness": config.HARNESS,
                        "port": config.DAEMON_PORT,
                        "pid": os.getpid(),
                    },
                )
                if lease.acquired:
                    leases[unit_id] = lease
                    logger.info("ownership active: %s", unit_id)
                else:
                    leases.pop(unit_id, None)
                    logger.info("ownership standby: %s reason=%s", unit_id, lease.message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("ownership heartbeat failed: %s", exc)
        await asyncio.sleep(interval)


# --- App Factory ---

def create_app(state_dir: Optional[Path] = None) -> FastAPI:
    """Create the Sentinel daemon app."""

    ds = DaemonState(state_dir=state_dir)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        base_state_dir = state_dir or config.STATE_DIR
        # Phase 2: announce harness/state/port triple at startup so logs make
        # the dispatch unambiguous when both daemons run concurrently.
        logger.info(
            "Sentinel harness=%s state_dir=%s port=%d",
            config.HARNESS, base_state_dir, config.DAEMON_PORT,
        )
        pid_path = base_state_dir / f"daemon-{config.DAEMON_PORT}.pid"
        pid_path.parent.mkdir(parents=True, exist_ok=True)
        pid_path.write_text(str(os.getpid()))

        # R1: Persistent bearer token — reuse across restarts to prevent stale tokens
        # in running Claude Code sessions. Only generate on first start.
        token_path = base_state_dir / "daemon-token"
        if token_path.exists():
            token = token_path.read_text().strip()
            if token and len(token) > 16:
                logger.info("Reusing existing daemon access file")
            else:
                token = secrets.token_urlsafe(32)
                token_path.write_text(token)
                os.chmod(str(token_path), 0o600)
                logger.info("Replaced invalid daemon access file")
        else:
            token = secrets.token_urlsafe(32)
            token_path.write_text(token)
            os.chmod(str(token_path), 0o600)
            logger.info("Generated daemon access file")
        app.state.auth_token = token

        # Gap 3: Shadow registry — recover orphaned workers from crash
        try:
            from shadow_registry import ShadowRegistry
            shadow = ShadowRegistry()
            orphans = shadow.detect_orphans(set())
            if orphans:
                logger.warning("Hive: %d orphaned workers detected from crash recovery", len(orphans))
                for orphan in orphans:
                    shadow.deregister(orphan.worker_id, status="cleaned")
                    if orphan.worktree_path:
                        import subprocess as _sp
                        _sp.run(["git", "worktree", "remove", "--force", orphan.worktree_path],
                                capture_output=True, timeout=10)
        except Exception as e:
            logger.debug("Shadow registry recovery: %s", e)

        # Autoresearch background task — split into phase A (per-project) + phase B (cross-project).
        # Per SPEC_AUTORESEARCH_SPLIT.md: phase A runs run_cycle() per project, no
        # registry walk and no subprocess. Phase B runs run_cross_project_cycle()
        # once, walks registry exactly once, and fans out the grouped hypotheses
        # to each source project's library via _integrate(target_state=...).
        autoresearch_task = None
        if config.AUTORESEARCH_ENABLED:
            async def autoresearch_loop():
                interval = config.AUTORESEARCH_INTERVAL_MINUTES * 60
                while True:
                    await asyncio.sleep(interval)
                    try:
                        with LeaseGuard("autoresearch.scheduler", "daemon autoresearch cycle") as lease:
                            if not lease.acquired:
                                logger.info("AutoResearch standby: %s", lease.message)
                                continue
                        # ----- Phase A: per-project cycles -----
                            for project_path, s in list(ds.project_states.items()):
                                cycle = AutoResearchLoop(state_manager=s)
                                try:
                                    findings = await asyncio.wait_for(
                                        asyncio.to_thread(cycle.run_cycle),
                                        timeout=30.0,
                                    )
                                except asyncio.TimeoutError:
                                    logger.warning(
                                        "autoresearch phase A cycle for %s exceeded 30s — skipping",
                                        project_path,
                                    )
                                    continue
                                if findings:
                                    log_event(
                                        s.state_dir / "event_log.jsonl",
                                        "autoresearch_cycle",
                                        {
                                            "phase": "A",
                                            "findings": len(findings),
                                            "project": config.project_id(project_path),
                                            "fencing_token": lease.fencing_token,
                                        },
                                    )

                            # ----- Phase B: single cross-project cycle + fan-out -----
                            # Build a pid -> StateManager map for the cross-project orchestrator.
                            from state import StateManager as _StateManager
                            pid_to_state: dict[str, _StateManager] = {}
                            for project_path, s in list(ds.project_states.items()):
                                try:
                                    pid_to_state[config.project_id(project_path)] = s
                                except Exception:
                                    continue

                            cross_loop = AutoResearchLoop(state_manager=ds.global_state)
                            try:
                                grouped = await asyncio.wait_for(
                                    asyncio.to_thread(cross_loop.run_cross_project_cycle, pid_to_state),
                                    timeout=config.AUTORESEARCH_CROSS_TIMEOUT_S,
                                )
                            except asyncio.TimeoutError:
                                logger.warning(
                                    "autoresearch phase B exceeded %.1fs — dropping cross-project pass for this cycle",
                                    config.AUTORESEARCH_CROSS_TIMEOUT_S,
                                )
                                grouped = {}

                            # Fan out: each source pid's hypotheses route to its own library.
                            total_cross_findings = 0
                            for source_pid, hyps in grouped.items():
                                target_state = pid_to_state.get(source_pid)
                                if target_state is None:
                                    logger.debug(
                                        "phase B: no state for source pid %s; %d hyps dropped",
                                        source_pid, len(hyps),
                                    )
                                    continue
                                try:
                                    cross_findings = await asyncio.to_thread(
                                        cross_loop._integrate, hyps, target_state,
                                    )
                                except Exception as e:
                                    logger.warning("phase B integrate failed for %s: %s", source_pid, e)
                                    continue
                                if cross_findings:
                                    total_cross_findings += len(cross_findings)
                                    log_event(
                                        target_state.state_dir / "event_log.jsonl",
                                        "autoresearch_cycle",
                                        {
                                            "phase": "B",
                                            "findings": len(cross_findings),
                                            "project": source_pid,
                                            "source": "cross_project_routing",
                                            "fencing_token": lease.fencing_token,
                                        },
                                    )
                            if total_cross_findings:
                                logger.info(
                                    "autoresearch phase B routed %d findings across %d projects",
                                    total_cross_findings, len(grouped),
                                )
                    except asyncio.CancelledError:
                        break
                    except Exception as e:
                        logger.error(f"AutoResearch cycle failed: {e}")

            autoresearch_task = asyncio.create_task(autoresearch_loop())
            logger.info(f"AutoResearch enabled: every {config.AUTORESEARCH_INTERVAL_MINUTES}m")

        # Meta-AutoResearch background task (2x AutoResearch interval)
        meta_ar_task = None
        if config.AUTORESEARCH_ENABLED:
            async def meta_autoresearch_loop():
                interval = config.AUTORESEARCH_INTERVAL_MINUTES * 2 * 60
                await asyncio.sleep(interval)  # initial delay: let AutoResearch run first
                while True:
                    try:
                        with LeaseGuard("meta_autoresearch.scheduler", "daemon meta-autoresearch cycle") as lease:
                            if not lease.acquired:
                                logger.info("Meta-AutoResearch standby: %s", lease.message)
                                await asyncio.sleep(interval)
                                continue
                            for project_path in list(ds.project_states.keys()):
                                s = ds.project_states[project_path]
                                mar = MetaAutoResearch(state_manager=s)
                                try:
                                    result = await asyncio.wait_for(
                                        asyncio.to_thread(mar.run_cycle),
                                        timeout=30.0,
                                    )
                                except asyncio.TimeoutError:
                                    logger.warning("meta_autoresearch cycle for %s exceeded 30s — skipping", project_path)
                                    continue
                                if result.get("evaluations", 0) > 0:
                                    log_event(
                                        s.state_dir / "event_log.jsonl",
                                        "meta_autoresearch_cycle",
                                        {
                                            "evaluations": result["evaluations"],
                                            "confirmed": result["confirmed"],
                                            "false_positives": result["false_positives"],
                                            "project": config.project_id(project_path),
                                            "fencing_token": lease.fencing_token,
                                        },
                                    )
                    except asyncio.CancelledError:
                        break
                    except Exception as e:
                        logger.error(f"Meta-AutoResearch cycle failed: {e}")
                    await asyncio.sleep(interval)

            meta_ar_task = asyncio.create_task(meta_autoresearch_loop())
            logger.info(f"Meta-AutoResearch enabled: every {config.AUTORESEARCH_INTERVAL_MINUTES * 2}m")

        # Consumption scheduling replaced by backpressure in route_event()

        # Tipping point detection — runs after GRPO cycles
        tipping_task = None
        async def tipping_detector():
            while True:
                await asyncio.sleep(300)  # Every 5 minutes
                try:
                    from grpo_tipping_detector import detect_tipping_points
                    for project_path in list(ds.project_states.keys()):
                        pid = config.project_id(project_path)
                        s = ds.project_states[project_path]
                        try:
                            alerts = await asyncio.wait_for(
                                asyncio.to_thread(detect_tipping_points, pid),
                                timeout=15.0,
                            )
                        except asyncio.TimeoutError:
                            logger.warning("tipping_detector for %s exceeded 15s — skipping", pid)
                            continue
                        for alert in alerts:
                            from models import Insight
                            insight = Insight(
                                insight_id=f"tipping-{alert['type']}-{pid[:8]}",
                                mode="arch_sentinel",
                                injectable_text=f"[SENTINEL:ARCH_SENTINEL] TIPPING POINT: {alert['description']}",
                                confidence=alert.get("confidence", 0.85),
                                status="approved",
                            )
                            s.queue_injection(insight)
                except asyncio.CancelledError:
                    break
                except Exception as e:
                    logger.error(f"Tipping detector error: {e}")

        tipping_task = asyncio.create_task(tipping_detector())

        # /history ingester — periodic re-index of Claude Code JSONLs into the
        # conversation_rag FTS5 store. Each pass runs via asyncio.to_thread so
        # cold-index of thousands of JSONLs never blocks the event loop. Loop
        # has a 60s startup delay so FastAPI readiness completes first.
        history_ingester_task = None
        if config.HISTORY_ENABLED and config.HISTORY_AUTO_INGEST:
            from conversation_rag import ingester_loop as history_ingester_loop
            history_ingester_task = asyncio.create_task(
                history_ingester_loop(base_state_dir)
            )
            logger.info(
                "History ingester enabled: every %ds (after 60s startup delay)",
                config.HISTORY_INGESTER_INTERVAL_SECONDS,
            )

        # Autonomous mode controller — daemon-side event consumption
        # Replaces shell-loop auto-consumption with structured asyncio tasks.
        # Gated behind AUTO_CONSUME=true (same flag as terminal consumption loop).
        auto_consume_task = None
        if config.AUTO_CONSUME:
            async def auto_consume_loop():
                """Daemon-side consumption: advance mode cursors and run analysis."""
                interval = int(os.environ.get("SENTINEL_POLL_INTERVAL", "300"))
                min_events = int(os.environ.get("SENTINEL_MIN_EVENTS", "10"))
                await asyncio.sleep(60)  # Initial delay: let events accumulate
                while True:
                    try:
                        for project_path in list(ds.project_states.keys()):
                            s = ds.project_states[project_path]
                            pid = config.project_id(project_path)
                            # Skip learning mode projects — mode terminals
                            # consume at their own pace via sentinel-learn-mode.sh.
                            # Auto-advancing cursors here races past learner
                            # questions before modes can see them.
                            learn_cfg = s.state_dir / "learning" / "config.json"
                            if learn_cfg.exists():
                                continue
                            for mode in config.MODES:
                                depth = s.queue_depth(mode)
                                if depth < min_events:
                                    continue
                                # Advance cursor — the critical missing step
                                try:
                                    cursor = s.load_cursor(mode)
                                    events = s.read_events_since(mode, cursor)
                                    if events:
                                        last_id = events[-1].get("event_id", "")
                                        if last_id:
                                            s.save_cursor(mode, last_id)
                                except Exception as e:
                                    logger.debug("Auto-consume cursor advance %s/%s failed: %s", pid, mode, e)

                                # Run autoresearch with fresh context
                                try:
                                    cycle = AutoResearchLoop(state_manager=s)
                                    findings = await asyncio.wait_for(
                                        asyncio.to_thread(cycle.run_cycle),
                                        timeout=30.0,
                                    )
                                    if findings:
                                        log_event(
                                            s.state_dir / "event_log.jsonl",
                                            "auto_consume_cycle",
                                            {
                                                "mode": mode,
                                                "depth": depth,
                                                "findings": len(findings),
                                                "project": pid,
                                                "cursor_advanced": True,
                                            },
                                        )
                                except asyncio.TimeoutError:
                                    logger.warning("auto-consume autoresearch %s/%s exceeded 30s — skipping", pid, mode)
                                except Exception as e:
                                    logger.debug("Auto-consume %s/%s failed: %s", pid, mode, e)
                    except asyncio.CancelledError:
                        break
                    except Exception as e:
                        logger.error("Auto-consume loop error: %s", e)
                    await asyncio.sleep(interval)

            auto_consume_task = asyncio.create_task(auto_consume_loop())
            logger.info("Autonomous mode controller enabled: poll every %ss",
                        os.environ.get("SENTINEL_POLL_INTERVAL", "300"))

        # Autonomous batch execution — drains high-confidence pending injections
        auto_batch_task = None
        if config.AUTO_CONSUME:
            async def auto_batch_loop():
                """Auto-execute pending injections with confidence >= 0.95 and age >= 30min.

                Safety caps:
                - Max 5 executions per cycle (prevents burst drain)
                - Idempotency/audit reservation before any mutation
                - SENTINEL_AUTO_BATCH_DRY_RUN records would-execute rows only
                - stale_pileup.jsonl capped at 500 entries (prevents unbounded growth)
                """
                from datetime import datetime as _dt, timezone as _tz
                from autonomous_batch_audit import AutonomousBatchAudit

                MAX_EXECUTIONS_PER_CYCLE = int(os.environ.get("SENTINEL_AUTO_BATCH_MAX_ACTIONS", "5"))
                MAX_STALE_PILEUP_ENTRIES = 500
                MIN_CONFIDENCE = float(os.environ.get("SENTINEL_AUTO_BATCH_MIN_CONFIDENCE", "0.95"))
                MIN_AGE_MINUTES = float(os.environ.get("SENTINEL_AUTO_BATCH_MIN_AGE_MINUTES", "30"))
                DRY_RUN = _env_enabled("SENTINEL_AUTO_BATCH_DRY_RUN")
                startup_delay = float(os.environ.get("SENTINEL_AUTO_BATCH_STARTUP_DELAY_SECONDS", "120"))
                await asyncio.sleep(max(0.0, startup_delay))  # Let system stabilize
                while True:
                    try:
                        with LeaseGuard("autonomous_batch.executor", "daemon autonomous batch cycle") as lease:
                            if not lease.acquired:
                                logger.info("Autonomous batch standby: %s", lease.message)
                                await asyncio.sleep(900)
                                continue
                            for project_path in list(ds.project_states.keys()):
                                s = ds.project_states[project_path]
                                pid = config.project_id(project_path)
                                pending = s.read_pending_injections()
                                now = _dt.now(_tz.utc)
                                executed = []
                                surviving = []
                                dry_run_count = 0
                                duplicate_count = 0
                                audit = AutonomousBatchAudit(s.state_dir)
                                for inj in pending:
                                    raw_conf = inj.get("confidence", 0)
                                    try:
                                        conf = float(raw_conf or 0)
                                    except (TypeError, ValueError):
                                        conf = 0.0
                                    queued_str = inj.get("queued_at", "")
                                    age_minutes = 0
                                    if queued_str:
                                        try:
                                            queued_at = _dt.fromisoformat(queued_str)
                                            age_minutes = (now - queued_at).total_seconds() / 60
                                        except (ValueError, TypeError):
                                            pass
                                    if conf >= MIN_CONFIDENCE and age_minutes >= MIN_AGE_MINUTES and len(executed) < MAX_EXECUTIONS_PER_CYCLE:
                                        reservation = audit.reserve(
                                            project=pid,
                                            injection=inj,
                                            fencing_token=lease.fencing_token,
                                            confidence=conf,
                                            age_minutes=float(age_minutes),
                                            dry_run=DRY_RUN,
                                        )
                                        if reservation.dry_run:
                                            dry_run_count += 1
                                            surviving.append(inj)
                                            continue
                                        if not reservation.allowed:
                                            duplicate_count += 1
                                            surviving.append(inj)
                                            continue
                                        inj["executed_at"] = now.isoformat()
                                        inj["reason"] = "auto_batch"
                                        inj["executor"] = "auto_batch"
                                        inj["fencing_token"] = lease.fencing_token
                                        inj["execution_key"] = reservation.execution_key
                                        inj["_audit_id"] = reservation.audit_id
                                        executed.append(inj)
                                    else:
                                        surviving.append(inj)

                                if executed or dry_run_count or duplicate_count:
                                    pileup_path = s.state_dir / "stale_pileup.jsonl"
                                    import json as _json
                                    audit_ids = {id(e): e.get("_audit_id") for e in executed}
                                    try:
                                        if executed:
                                            with pileup_path.open("a") as f:
                                                for e in executed:
                                                    e.pop("_audit_id", None)
                                                    f.write(_json.dumps(e) + "\n")
                                            # Cap stale_pileup.jsonl at MAX_STALE_PILEUP_ENTRIES
                                            if pileup_path.exists():
                                                lines = pileup_path.read_text().splitlines()
                                                if len(lines) > MAX_STALE_PILEUP_ENTRIES:
                                                    pileup_path.write_text("\n".join(lines[-MAX_STALE_PILEUP_ENTRIES:]) + "\n")
                                            s.rewrite_pending_injections(surviving)
                                            for e in executed:
                                                audit_id = audit_ids.get(id(e))
                                                if audit_id:
                                                    audit.mark_executed(
                                                        audit_id,
                                                        {
                                                            "executed_at": e["executed_at"],
                                                            "execution_key": e["execution_key"],
                                                        },
                                                    )
                                    except Exception as exc:
                                        for e in executed:
                                            audit_id = audit_ids.get(id(e)) or e.get("_audit_id")
                                            if audit_id:
                                                try:
                                                    audit.mark_failed(audit_id, str(exc))
                                                except Exception:
                                                    pass
                                        raise
                                    log_event(
                                        s.state_dir / "event_log.jsonl",
                                        "auto_batch_execute",
                                        {
                                            "project": pid,
                                            "executed_count": len(executed),
                                            "executed_ids": [e.get("insight_id", "") for e in executed],
                                            "dry_run_count": dry_run_count,
                                            "duplicate_count": duplicate_count,
                                            "remaining": len(surviving),
                                            "capped": len(executed) >= MAX_EXECUTIONS_PER_CYCLE,
                                            "fencing_token": lease.fencing_token,
                                            "dry_run": DRY_RUN,
                                        },
                                    )
                                    logger.info("Auto-batch executed %d injections for %s", len(executed), pid)
                    except asyncio.CancelledError:
                        break
                    except Exception as e:
                        logger.error("Auto-batch loop error: %s", e)
                    await asyncio.sleep(900)  # Every 15 minutes

            auto_batch_task = asyncio.create_task(auto_batch_loop())
            logger.info("Autonomous batch execution enabled (conf>=0.95, age>=30m, every 15m)")

        ml_reducer_task = None
        if config.HARNESS == "claude" and _env_enabled("SENTINEL_ML_REDUCER_ENABLED"):
            async def ml_reducer_loop():
                interval = int(os.environ.get("SENTINEL_ML_WORKER_INTERVAL_SECONDS", "300"))
                await asyncio.sleep(30)
                while True:
                    try:
                        with LeaseGuard("meta_grpo.reducer", "daemon ml reducer cycle") as lease:
                            if not lease.acquired:
                                logger.info("ML reducer standby: %s", lease.message)
                            else:
                                from ml_reducer import MLReducer

                                snapshot = await asyncio.to_thread(
                                    MLReducer(base_state_dir).run_once,
                                    fencing_token=lease.fencing_token,
                                )
                                logger.info(
                                    "ML reducer snapshot %s from %d grpo events",
                                    snapshot.get("snapshot_hash"),
                                    snapshot.get("event_counts", {}).get("grpo_events", 0),
                                )
                    except asyncio.CancelledError:
                        break
                    except Exception as e:
                        logger.error("ML reducer loop error: %s", e)
                    await asyncio.sleep(interval)

            ml_reducer_task = asyncio.create_task(ml_reducer_loop())
            logger.info("ML reducer enabled: every %ss", os.environ.get("SENTINEL_ML_WORKER_INTERVAL_SECONDS", "300"))

        ml_promoter_task = None
        if config.HARNESS == "claude" and _env_enabled("SENTINEL_ML_PROMOTER_ENABLED"):
            async def ml_promoter_loop():
                interval = int(os.environ.get("SENTINEL_ML_WORKER_INTERVAL_SECONDS", "300"))
                await asyncio.sleep(45)
                while True:
                    try:
                        with LeaseGuard("meta_weight.promoter", "daemon ml promoter cycle") as lease:
                            if not lease.acquired:
                                logger.info("ML promoter standby: %s", lease.message)
                            else:
                                from ml_promoter import MLPromoter

                                manifest = await asyncio.to_thread(
                                    MLPromoter(base_state_dir).run_once,
                                    fencing_token=lease.fencing_token,
                                )
                                logger.info(
                                    "ML promoter %s manifest %s",
                                    manifest.get("reason"),
                                    manifest.get("manifest_hash"),
                                )
                    except asyncio.CancelledError:
                        break
                    except Exception as e:
                        logger.error("ML promoter loop error: %s", e)
                    await asyncio.sleep(interval)

            ml_promoter_task = asyncio.create_task(ml_promoter_loop())
            logger.info("ML promoter enabled: every %ss", os.environ.get("SENTINEL_ML_WORKER_INTERVAL_SECONDS", "300"))

        lease_heartbeat_task = None
        daemon_units = _daemon_owned_units()
        if daemon_units:
            lease_heartbeat_task = asyncio.create_task(_lease_heartbeat_loop(daemon_units))
            logger.info("Background ownership heartbeat enabled: %s", ", ".join(daemon_units))

        yield

        # Cleanup
        if lease_heartbeat_task is not None:
            lease_heartbeat_task.cancel()
            try:
                await lease_heartbeat_task
            except asyncio.CancelledError:
                pass

        if autoresearch_task is not None:
            autoresearch_task.cancel()
            try:
                await autoresearch_task
            except asyncio.CancelledError:
                pass

        if meta_ar_task is not None:
            meta_ar_task.cancel()
            try:
                await meta_ar_task
            except asyncio.CancelledError:
                pass

        if tipping_task is not None:
            tipping_task.cancel()
            try:
                await tipping_task
            except asyncio.CancelledError:
                pass

        if history_ingester_task is not None:
            history_ingester_task.cancel()
            try:
                await history_ingester_task
            except asyncio.CancelledError:
                pass

        if auto_consume_task is not None:
            auto_consume_task.cancel()
            try:
                await auto_consume_task
            except asyncio.CancelledError:
                pass

        if auto_batch_task is not None:
            auto_batch_task.cancel()
            try:
                await auto_batch_task
            except asyncio.CancelledError:
                pass

        if ml_reducer_task is not None:
            ml_reducer_task.cancel()
            try:
                await ml_reducer_task
            except asyncio.CancelledError:
                pass

        if ml_promoter_task is not None:
            ml_promoter_task.cancel()
            try:
                await ml_promoter_task
            except asyncio.CancelledError:
                pass

        # Final GRPO (OT P2: bounded by a 5s total budget — without this,
        # 18 projects × 6 modes = 108 sequential awaits could hang shutdown
        # for minutes when any single tune_async is slow. Skipping remaining
        # tunes on timeout is safe: GRPO state is checkpointed incrementally.)
        async def _flush_grpo():
            for project_path in ds.project_interactions:
                all_ints = [i for s in ds.project_interactions[project_path].values() for i in s]
                if not all_ints:
                    continue
                grpo = ds.project_grpos.get(project_path)
                if not grpo:
                    continue
                for mode in config.MODES:
                    await grpo.tune_async(mode, all_ints)
        try:
            await asyncio.wait_for(_flush_grpo(), timeout=5.0)
        except asyncio.TimeoutError:
            logger.warning("GRPO shutdown flush exceeded 5s budget — skipping remainder")
        except Exception as e:
            logger.error("GRPO shutdown flush failed: %s", e)
        if pid_path.exists():
            pid_path.unlink()
        # Token is intentionally NOT deleted on shutdown — it persists across
        # restarts so running Claude Code sessions don't lose auth. (Fix for
        # the 7-stale-tokens problem where every restart generated a new token.)

    app = FastAPI(title="Sentinel Daemon", lifespan=lifespan)

    # Auth middleware
    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        if request.url.path == "/health":
            return await call_next(request)

        token = getattr(request.app.state, "auth_token", None)
        if token is None:
            return await call_next(request)

        # Hook paths: validate either _token (Claude Code HTTP-hook constraint)
        # or `Authorization: Bearer` (Codex command-hook bridge — Phase 3).
        if request.url.path.startswith("/hook/"):
            query_token = request.query_params.get("_token", "")
            auth_header = request.headers.get("authorization", "")
            query_ok = (
                bool(query_token)
                and secrets.compare_digest(query_token, token)
            )
            header_ok = (
                bool(auth_header)
                and secrets.compare_digest(auth_header, f"Bearer {token}")
            )
            if query_ok or header_ok:
                return await call_next(request)
            if not query_token and not auth_header:
                # Legacy: allow with warning. Some pre-existing Claude Code
                # hook configs lack _token; do not regress them.
                logger.warning(
                    "Hook request without auth: %s "
                    "(re-run sentinel-watch to fix)",
                    request.url.path,
                )
                return await call_next(request)
            # Either was present but wrong — reject.
            return JSONResponse(
                status_code=401,
                content={"detail": "Invalid hook authentication token"},
            )

        auth_header = request.headers.get("authorization", "")
        query_token = request.query_params.get("_token", "")

        header_ok = secrets.compare_digest(auth_header, f"Bearer {token}") if auth_header else False
        param_ok = secrets.compare_digest(query_token, token) if query_token else False

        if header_ok or param_ok:
            return await call_next(request)

        return JSONResponse(
            status_code=401,
            content={"detail": "Invalid or missing authentication token"},
        )

    # Register routes from handler modules
    register_hook_routes(app, ds)
    register_api_routes(app, ds)
    from daemon_workstate_api import register_workstate_routes
    register_workstate_routes(app, ds)
    from daemon_model_status_api import register_model_status_routes
    register_model_status_routes(app, ds)
    from daemon_substrate_api import register_substrate_routes
    register_substrate_routes(app, ds)

    # /history endpoint — past-session retrieval over conversation_rag.db
    if config.HISTORY_ENABLED:
        from daemon_history_api import register_history_routes
        register_history_routes(app, ds)
        logger.info("History endpoint registered (/history, /history/reindex)")

    # Sandbox routes (simulation, triage, A/B testing, CEGL, etc.)
    from daemon_sandbox_api import register_sandbox_routes
    register_sandbox_routes(app, ds)

    # ForgeStream bridge routes (guarded by config flag OR test mode)
    if config.FORGESTREAM_BRIDGE_ENABLED or config.FORGESTREAM_TEST_MODE:
        from daemon_forgestream_api import register_forgestream_routes
        register_forgestream_routes(app, ds)
        if config.FORGESTREAM_TEST_MODE:
            logger.info("ForgeStream bridge: TEST MODE (fixture-backed, token subcap=%d)", config.FORGESTREAM_TOKEN_SUBCAP)
        else:
            logger.info("ForgeStream bridge: enabled (token subcap=%d)", config.FORGESTREAM_TOKEN_SUBCAP)

    return app


# --- CLI Entry Point ---

def main():
    import faulthandler
    import uvicorn

    app = create_app()

    # SIGTERM watchdog. The previous handler was just `sys.exit(0)` to escape
    # FastAPI lifespan hangs, but it can't run when the event-loop thread is
    # pinned in a C extension (sync httpx, subprocess.run, sqlite). The root
    # cause has since been addressed by wrapping all sync work in
    # asyncio.to_thread + per-cycle wait_for budgets. This handler stays as a
    # belt-and-suspenders: dump every thread's stack to stderr (forensics for
    # the next time something blocks), then sys.exit. If sys.exit can't run
    # because we're still stuck in C code, SIGALRM fires after 5s and
    # os._exit forces termination at the kernel level — no external SIGKILL
    # required. faulthandler.enable() also dumps tracebacks on uncaught
    # exceptions and segfaults.
    def handle_sigterm(signum, frame):
        faulthandler.dump_traceback()
        signal.signal(signal.SIGALRM, lambda *_: os._exit(1))
        signal.alarm(5)
        sys.exit(0)

    signal.signal(signal.SIGTERM, handle_sigterm)
    faulthandler.enable()
    uvicorn.run(app, host=config.DAEMON_HOST, port=config.DAEMON_PORT)


if __name__ == "__main__":
    main()
