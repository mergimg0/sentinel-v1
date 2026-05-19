"""Append-only shared event writer for Sentinel durable state."""

from __future__ import annotations

import hashlib
import json
import logging
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from control_sql import resolve_docker
from node_identity import get_node_id
from retry_spool import RetrySpool

logger = logging.getLogger("sentinel.event_store")

EVENT_TABLES = {
    "sentinel_events",
    "context_library_events",
    "learning_events",
    "grpo_events",
    "meta_weight_events",
    "artifact_events",
}


def _json_default(value: Any) -> str:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def canonical_hash(*parts: Any) -> str:
    blob = json.dumps(parts, default=_json_default, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    text = str(value)
    return "'" + text.replace("'", "''") + "'"


def _jsonb_literal(value: Any) -> str:
    text = json.dumps(value, default=_json_default, sort_keys=True)
    return _sql_literal(text) + "::jsonb"


def _exception_text(exc: Exception) -> str:
    stderr = getattr(exc, "stderr", None)
    if stderr:
        return f"{exc}; stderr={stderr}"
    return str(exc)


class EventWriter:
    """Best-effort event table writer.

    Existing JSON/JSONL files remain the compatibility surface. This writer
    never raises into hook paths; failures go to a local retry spool.
    """

    def __init__(self, state_dir: Path, *, docker: str = "docker"):
        self.state_dir = state_dir
        self.node_id = get_node_id(state_dir)
        self.docker = resolve_docker(docker)
        self.spool = RetrySpool(state_dir)

    def _project_id(self) -> str:
        parts = self.state_dir.parts
        if "projects" in parts:
            idx = parts.index("projects")
            if idx + 1 < len(parts):
                return parts[idx + 1]
        return ""

    def write_event(
        self,
        table: str,
        event_type: str,
        payload: dict,
        *,
        project: str = "",
        session_id: str = "",
        mode: str = "",
        content_hash: str = "",
        artifact_uri: str = "",
        extra: dict | None = None,
    ) -> bool:
        if table not in EVENT_TABLES:
            raise ValueError(f"unsupported event table: {table}")

        project = project or self._project_id()
        content_hash = content_hash or canonical_hash(
            table, self.node_id, event_type, project, session_id, mode, payload
        )
        event = {
            "table": table,
            "event_type": event_type,
            "origin_node": self.node_id,
            "project": project,
            "session_id": session_id,
            "mode": mode,
            "payload": payload,
            "content_hash": content_hash,
            "artifact_uri": artifact_uri,
            "extra": extra or {},
        }

        try:
            self._insert(event)
            return True
        except Exception as exc:
            logger.debug("shared event write spooled: %s", exc)
            self.spool.append(event, _exception_text(exc))
            return False

    def flush_spool(self, limit: int = 100) -> dict[str, int]:
        """Flush a bounded retry batch.

        Successful entries are appended to retry_spool.acked.jsonl. Failed
        entries stay in retry_spool.jsonl with updated error text. Unread
        entries beyond the batch limit are preserved.
        """
        entries = self.spool.read(limit=limit)
        remaining: list[dict] = []
        acked = 0
        failed = 0
        for entry in entries:
            event = entry.get("event") or {}
            try:
                self._insert(event)
            except Exception as exc:
                retry_entry = dict(entry)
                retry_entry["last_attempt_at"] = datetime.now(timezone.utc).isoformat()
                retry_entry["error"] = _exception_text(exc)[:500]
                remaining.append(retry_entry)
                failed += 1
                continue
            self.spool.acknowledge(entry)
            acked += 1
        self.spool.replace_processed(len(entries), remaining)
        return {"attempted": len(entries), "acked": acked, "failed": failed}

    def _insert(self, event: dict) -> None:
        table = event["table"]
        columns = [
            "origin_node",
            "event_ts",
            "event_type",
            "project",
            "session_id",
            "mode",
            "payload",
            "content_hash",
            "artifact_uri",
        ]
        values = [
            _sql_literal(event["origin_node"]),
            _sql_literal(datetime.now(timezone.utc).isoformat()),
            _sql_literal(event["event_type"]),
            _sql_literal(event["project"]),
            _sql_literal(event["session_id"]),
            _sql_literal(event["mode"]),
            _jsonb_literal(event["payload"]),
            _sql_literal(event["content_hash"]),
            _sql_literal(event["artifact_uri"]),
        ]

        extra = event.get("extra") or {}
        allowed_extra = {
            "context_library_events": {"content", "embedding"},
            "grpo_events": {"reward", "scope"},
            "meta_weight_events": {"weight_key", "weight_delta"},
            "artifact_events": {"artifact_hash", "artifact_bytes"},
        }.get(table, set())

        for key in sorted(allowed_extra & set(extra)):
            columns.append(key)
            if key in {"reward", "weight_delta", "artifact_bytes"} and extra[key] is not None:
                values.append(str(extra[key]))
            elif key == "embedding" and extra[key] is not None:
                values.append(_sql_literal(extra[key]) + "::vector")
            else:
                values.append(_sql_literal(extra[key]))

        sql = (
            f"INSERT INTO {table} ({', '.join(columns)}) "
            f"VALUES ({', '.join(values)}) "
            "ON CONFLICT DO NOTHING;"
        )

        subprocess.run(
            [
                self.docker,
                "exec",
                "-i",
                "continuous-claude-postgres",
                "psql",
                "-U",
                "claude",
                "-d",
                "continuous_claude",
                "-v",
                "ON_ERROR_STOP=1",
                "-q",
            ],
            input=sql,
            text=True,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=5,
        )
