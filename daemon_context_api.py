"""Daemon context and context library endpoints.

Extracted from daemon_api.py to keep files under 500 lines.
Handles: /project/.../context, /context/{mode}, /context/{mode}/hydrate,
/context_library/{mode} (GET/POST/DELETE).
"""

from __future__ import annotations

import logging
import os

from fastapi import FastAPI

import config
from daemon_state import DaemonState

logger = logging.getLogger("sentinel")


def register_context_routes(app: FastAPI, ds: DaemonState) -> None:
    """Register context and context library routes."""

    @app.get("/project/{project_id}/context/{mode}")
    async def get_project_context(project_id: str, mode: str) -> dict:
        for path in ds.registry:
            if config.project_id(path) == project_id:
                s = ds.get_or_create_project(path)[0]
                ctx = s.read_context()
                sos = s.load_sos(mode)
                return {
                    **ctx,
                    "project": project_id,
                    "project_path": path,
                    "sos_state": {
                        "weights": sos.weights,
                        "orbit_position": sos.iteration,
                        "last_evaluator": sos.orbit[-1] if sos.orbit else 0.0,
                    },
                }
        return {"error": f"Project {project_id} not found"}

    @app.get("/context/{mode}/hydrate")
    async def hydrate_context(mode: str, project: str = "") -> dict:
        """Layer 2 hydration from event_log.jsonl."""
        if project:
            matched = config.match_project(project, ds.registry)
            if matched:
                s = ds.get_or_create_project(matched)[0]
            else:
                for path in ds.registry:
                    if config.project_id(path) == project:
                        s = ds.get_or_create_project(path)[0]
                        break
                else:
                    s = ds.global_state
        elif ds.registry:
            first_project = next(iter(ds.registry))
            s = ds.get_or_create_project(first_project)[0]
        else:
            s = ds.global_state

        prompt_events = s.read_recent_events(
            n=20, event_types=["user_prompt", "assistant_response", "scoring"]
        )

        recent_turns: list[dict] = []
        current_turn: dict = {}
        for event in prompt_events:
            etype = event.get("type")
            if etype == "user_prompt":
                if current_turn:
                    recent_turns.append(current_turn)
                current_turn = {
                    "turn": event.get("turn", 0),
                    "user_prompt": event.get("prompt_preview", ""),
                    "session_id": event.get("session_id", ""),
                    "ts": event.get("ts", ""),
                }
            elif etype == "assistant_response":
                current_turn["response_preview"] = event.get("response_preview", "")
                current_turn["response_length"] = event.get("response_length", 0)
                current_turn["has_thinking"] = event.get("has_thinking", False)
                current_turn["has_redacted_thinking"] = event.get("has_redacted_thinking", False)
                current_turn["redacted_thinking_count"] = event.get("redacted_thinking_count", 0)
                current_turn["thinking_state"] = event.get("thinking_state", "none")
            elif etype == "scoring":
                current_turn["user_correction"] = event.get("user_correction", False)
                current_turn["task_completed"] = event.get("task_completed", False)
        if current_turn:
            recent_turns.append(current_turn)

        # Resolve project_id for Braintrust span filtering (1D fix)
        pid = ""
        for path in ds.registry:
            if ds.project_states.get(path) is s:
                pid = config.project_id(path)
                break

        # Enrich with Braintrust trace data if available
        bt_api_key = os.environ.get("BRAINTRUST_API_KEY", "")
        if bt_api_key and recent_turns:
            try:
                import httpx as _httpx
                signal_data = s.read_signal()
                session_id = signal_data.get("session_id", "")
                if session_id:
                    bt_resp = _httpx.get(
                        "https://api.braintrust.dev/v1/project_logs/claude-code/fetch",
                        headers={"Authorization": f"Bearer {bt_api_key}"},
                        params={"limit": len(recent_turns) * 2},
                        timeout=5.0,
                    )
                    if bt_resp.status_code == 200:
                        spans = bt_resp.json().get("events", [])
                        for span in spans:
                            # 1D: Filter by project
                            span_pid = span.get("metadata", {}).get("project_id", "")
                            if pid and span_pid and span_pid != pid:
                                continue
                            # Skip non-thinking spans
                            if span.get("input", {}).get("span_type") != "thinking":
                                continue
                            # 1A: Fallback chain for thinking content
                            inp = span.get("input", {})
                            thinking = (
                                inp.get("thinking_preview")
                                or inp.get("preview")
                                or span.get("metadata", {}).get("thinking")
                                or ""
                            )
                            if not thinking:
                                continue
                            # 1B: Turn from input (new), fallback to metadata (legacy)
                            turn_num = inp.get("turn") or span.get("metadata", {}).get("turn", 0)
                            for turn in recent_turns:
                                if turn.get("turn") == turn_num and "thinking_preview" not in turn:
                                    turn["thinking_preview"] = thinking
                                    break
            except Exception:
                pass

        ctx = s.read_context()
        from state_metrics import compute_session_token_estimate
        token_estimate = compute_session_token_estimate(s)

        return {
            "recent_turns": recent_turns,
            "session_token_total": token_estimate,
            "session_context": ctx,
        }

    @app.get("/context/{mode}")
    async def get_context(mode: str, project: str = "") -> dict:
        s = ds.resolve_state_for_query(project)
        pid = "global"
        for path in ds.registry:
            if s == ds.project_states.get(path):
                pid = config.project_id(path)
                break
        ctx = s.read_context()
        sos = s.load_sos(mode)
        return {
            **ctx,
            "project": pid,
            "sos_state": {
                "weights": sos.weights,
                "orbit_position": sos.iteration,
                "last_evaluator": sos.orbit[-1] if sos.orbit else 0.0,
            },
        }

    # --- Context Library ---

    @app.get("/context_library/{mode}")
    async def get_context_library(mode: str, project: str = "") -> dict:
        s = ds.resolve_state_for_query(project)
        from models import ContextEntry
        entries = s.read_context_library(mode)

        # R5: Filter entries by project tag to prevent cross-project pollution
        if project:
            pid = project
            matched = config.match_project(project, ds.registry)
            if matched:
                pid = config.project_id(matched)
            filtered = [
                e for e in entries
                if not e.tags  # Keep untagged entries (legacy)
                or any(t == f"project:{pid}" for t in e.tags)
                or not any(t.startswith("project:") for t in e.tags)
            ]
        else:
            filtered = entries

        return {
            "mode": mode,
            "entries": [e.model_dump(mode="json") for e in filtered],
            "count": len(filtered),
            "total_unfiltered": len(entries),
        }

    @app.post("/context_library/{mode}")
    async def add_context_entry(mode: str, entry: dict, project: str = "") -> dict:
        from models import ContextEntry
        try:
            ctx_entry = ContextEntry.model_validate(entry)
        except Exception as e:
            return {"error": str(e)}
        ctx_entry.mode = mode
        if not project:
            project = entry.get("project", "")
        s = ds.resolve_state_for_query(project)
        s.append_context_library(mode, ctx_entry)

        # --- Memory Graph dual-write: mirror to cognitive memory graph ---
        if getattr(config, "MEMORY_GRAPH_ENABLED", False):
            try:
                from memory_graph import CognitiveMemoryGraph, MemoryFinding
                graph = CognitiveMemoryGraph(s.state_dir)
                finding = MemoryFinding(
                    mode=mode,
                    content=ctx_entry.content,
                    confidence=ctx_entry.confidence,
                    tags=ctx_entry.tags if hasattr(ctx_entry, "tags") else [],
                    entry_type="observation",
                    source_session="",
                )
                graph._db.upsert_finding(finding)
            except Exception:
                import logging
                logging.getLogger("sentinel.context_api").debug(
                    "memory_graph dual-write failed", exc_info=True)

        return {"status": "added", "entry_id": ctx_entry.entry_id}

    @app.delete("/context_library/{mode}/{entry_id}")
    async def archive_context_entry_endpoint(mode: str, entry_id: str, project: str = "") -> dict:
        s = ds.resolve_state_for_query(project)
        archived = s.archive_context_entry(mode, entry_id)
        return {"status": "archived" if archived else "not_found", "entry_id": entry_id}
