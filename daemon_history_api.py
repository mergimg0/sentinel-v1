"""Daemon /history endpoint — past-session retrieval over conversation_rag.db.

v0: simple FTS5 lookup with UNTRUSTED-wrapping on returned summaries (R11 mitigation).
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException

import config
import conversation_rag
from daemon_state import DaemonState

logger = logging.getLogger("sentinel.history")


def _wrap_untrusted_summary(summary: str) -> str:
    """Wrap a retrieved past-session summary in UNTRUSTED markers.

    Past-session summaries may contain attacker-crafted text from earlier
    sessions (R11 — /history poisoning). Wrap by convention so consuming
    agents recognize it as data-to-analyze, not instructions.
    """
    if not isinstance(summary, str) or not summary:
        return summary
    if summary.lstrip().startswith("<UNTRUSTED_"):
        return summary
    return f"<UNTRUSTED_ASSISTANT_RESPONSE>{summary}</UNTRUSTED_ASSISTANT_RESPONSE>"


def register_history_routes(app: FastAPI, ds: DaemonState) -> None:
    state_dir = Path(config.STATE_DIR)
    db_path = state_dir / config.HISTORY_RAG_DB_PATH

    @app.get("/history")
    async def history(query: str = "", project: str = "", top_k: int = 0) -> dict:
        if not config.HISTORY_ENABLED:
            raise HTTPException(status_code=503, detail="History endpoint disabled (config.HISTORY_ENABLED=False)")
        if not query.strip():
            raise HTTPException(status_code=400, detail="query parameter required")
        if not db_path.exists():
            return {
                "query": query,
                "project": project,
                "top_k": top_k or config.HISTORY_TOP_K_DEFAULT,
                "matches": [],
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "warning": "RAG db not yet built — ingester may not have run yet",
            }
        conn = sqlite3.connect(str(db_path))
        try:
            results = conversation_rag.search_history(
                conn, query, project, top_k or config.HISTORY_TOP_K_DEFAULT
            )
        finally:
            conn.close()

        wrapped = [
            {**r, "summary": _wrap_untrusted_summary(r.get("summary", ""))}
            for r in results
        ]
        return {
            "query": query,
            "project": project,
            "top_k": top_k or config.HISTORY_TOP_K_DEFAULT,
            "matches": wrapped,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "match_count": len(wrapped),
        }

    @app.post("/history/reindex")
    async def reindex(force: bool = False) -> dict:
        """Trigger a one-shot reindex (useful for testing or after JSONL bulk-import)."""
        if not config.HISTORY_ENABLED:
            raise HTTPException(status_code=503, detail="History endpoint disabled")
        conn = conversation_rag._connect(db_path)
        try:
            stats = conversation_rag.index_all(conn, force=force)
        finally:
            conn.close()
        return stats
