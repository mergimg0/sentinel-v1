"""Batch operations API — batch_queue, batch_drain, batch_execute.

Extracted from daemon_api.py for module size management.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from fastapi import FastAPI

import config
from daemon_hooks import log_event
from daemon_state import DaemonState

logger = logging.getLogger("sentinel")


def register_batch_routes(app: FastAPI, ds: DaemonState) -> None:
    """Register /batch_queue, /batch_drain, /batch_execute routes."""

    @app.get("/batch_queue")
    async def batch_queue(
        project: str = "",
        mode: str = "",
        min_confidence: float = 0.0,
        format: str = "structured",
    ) -> dict:
        """Return ALL pending injections as a structured batch (read-only)."""
        from meta_grpo import MetaGRPO
        s = ds.resolve_state_for_query(project)
        pending = s.read_pending_injections()

        if mode:
            pending = [p for p in pending if p.get("mode") == mode]
        if min_confidence > 0:
            pending = [p for p in pending if p.get("confidence", 0) >= min_confidence]

        meta = MetaGRPO(state_manager=s)
        meta_weights = meta.load_meta_weights()
        for p in pending:
            inj_mode = p.get("mode", "prompt_forge")
            mode_weight = meta_weights.get(inj_mode, 1.0 / max(len(config.MODES), 1))
            conf = p.get("confidence", 0.5)
            curated = 1.2
            p["_priority"] = mode_weight * conf * curated
        pending.sort(key=lambda p: p.get("_priority", 0), reverse=True)

        if format == "markdown":
            lines = [f"# Pending Injections ({len(pending)} total)\n"]
            for i, p in enumerate(pending, 1):
                iid = p.get("insight_id", "auto")
                inj_mode = p.get("mode", "?")
                conf = p.get("confidence", 0)
                chars = len(p.get("injectable_text", ""))
                lines.append(f"## {i}. [{inj_mode}] {iid} (conf={conf:.2f}, {chars} chars)\n")
                lines.append(p.get("injectable_text", ""))
                lines.append("\n---\n")
            return {"format": "markdown", "content": "\n".join(lines), "count": len(pending)}
        elif format == "raw":
            texts = [p.get("injectable_text", "") for p in pending]
            return {"format": "raw", "content": "\n\n---\n\n".join(texts), "count": len(pending)}
        else:
            max_delivery = config.MAX_TOKENS_PER_TURN * 4
            items = []
            for p in pending:
                chars = len(p.get("injectable_text", ""))
                items.append({
                    "insight_id": p.get("insight_id", "auto"),
                    "mode": p.get("mode", ""),
                    "confidence": p.get("confidence", 0),
                    "priority": round(p.get("_priority", 0), 4),
                    "chars": chars,
                    "oversized": chars > max_delivery,
                    "text_preview": p.get("injectable_text", "")[:200],
                    "full_text": p.get("injectable_text", ""),
                    "queued_at": p.get("queued_at", ""),
                    "parent_id": p.get("parent_id", ""),
                })
            oversized_count = sum(1 for i in items if i["oversized"])
            return {
                "format": "structured",
                "items": items,
                "count": len(items),
                "total_chars": sum(i["chars"] for i in items),
                "oversized_count": oversized_count,
                "oversized_note": f"{oversized_count} injections exceed {max_delivery}-char delivery limit — use /batch_queue for direct consumption" if oversized_count else None,
            }

    @app.post("/batch_drain")
    async def batch_drain(body: dict) -> dict:
        """Remove executed injections from pending queue."""
        project = body.get("project", "")
        insight_ids = body.get("insight_ids", [])
        drain_all = body.get("drain_all", False)
        s = ds.resolve_state_for_query(project)
        pending = s.read_pending_injections()

        now = datetime.now(timezone.utc).isoformat()
        pileup_path = s.state_dir / "stale_pileup.jsonl"

        if drain_all:
            with pileup_path.open("a") as f:
                for p in pending:
                    p["expired_at"] = now
                    p["reason"] = "batch_executed"
                    f.write(json.dumps(p) + "\n")
            s.rewrite_pending_injections([])
            log_event(s.state_dir / "event_log.jsonl", "batch_drained", {
                "count": len(pending), "drain_all": True, "project": project,
            })
            return {"drained": len(pending), "remaining": 0}

        if not insight_ids:
            return {"drained": 0, "remaining": len(pending)}

        ids_set = set(insight_ids)
        surviving = []
        drained = []
        for p in pending:
            if p.get("insight_id", "") in ids_set:
                p["expired_at"] = now
                p["reason"] = "batch_executed"
                drained.append(p)
            else:
                surviving.append(p)

        if drained:
            with pileup_path.open("a") as f:
                for d in drained:
                    f.write(json.dumps(d) + "\n")
        s.rewrite_pending_injections(surviving)

        log_event(s.state_dir / "event_log.jsonl", "batch_drained", {
            "count": len(drained),
            "ids": [d.get("insight_id", "") for d in drained],
            "project": project,
        })

        return {"drained": len(drained), "remaining": len(surviving)}

    @app.post("/batch_execute")
    async def batch_execute(body: dict) -> dict:
        """Mark injections as executed with attribution logging."""
        project = body.get("project", "")
        insight_ids = body.get("insight_ids", [])
        executor = body.get("executor", "manual")
        s = ds.resolve_state_for_query(project)

        if not insight_ids:
            return {"executed": 0, "error": "insight_ids required"}

        pending = s.read_pending_injections()
        ids_set = set(insight_ids)
        now = datetime.now(timezone.utc).isoformat()

        executed = []
        surviving = []
        for p in pending:
            iid = p.get("insight_id", "")
            if iid in ids_set:
                p["executed_at"] = now
                p["reason"] = "executed"
                p["executor"] = executor
                executed.append(p)
            else:
                surviving.append(p)

        if executed:
            pileup_path = s.state_dir / "stale_pileup.jsonl"
            with pileup_path.open("a") as f:
                for e in executed:
                    f.write(json.dumps(e) + "\n")
            s.rewrite_pending_injections(surviving)

            for e in executed:
                log_event(s.state_dir / "event_log.jsonl", "injection_executed", {
                    "insight_id": e.get("insight_id", ""),
                    "mode": e.get("mode", ""),
                    "origin_mode": e.get("origin_mode", ""),
                    "executor": executor,
                    "chars": len(e.get("injectable_text", "")),
                    "project": project,
                })

        return {
            "executed": len(executed),
            "remaining": len(surviving),
            "executed_ids": [e.get("insight_id", "") for e in executed],
        }
