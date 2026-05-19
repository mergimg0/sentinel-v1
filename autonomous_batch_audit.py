"""Audit and idempotency guard for autonomous batch execution."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import config
from control_sql import ControlSqlClient, resolve_docker
from node_identity import get_node_id

EXECUTION_KEY_VERSION = 1


def _json_default(value: Any) -> str:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=_json_default)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    return "'" + str(value).replace("'", "''") + "'"


def _jsonb_literal(value: Any) -> str:
    return _sql_literal(json.dumps(value, sort_keys=True, default=_json_default)) + "::jsonb"


def execution_key(project: str, injection: dict[str, Any]) -> str:
    """Return the stable idempotency key for one pending injection."""
    payload = {
        "version": EXECUTION_KEY_VERSION,
        "project": project,
        "insight_id": injection.get("insight_id", ""),
        "mode": injection.get("mode", ""),
        "queued_at": injection.get("queued_at", ""),
        "injectable_text_hash": _sha256(str(injection.get("injectable_text", ""))),
    }
    return _sha256(_canonical_json(payload))


@dataclass(frozen=True)
class AuditReservation:
    allowed: bool
    dry_run: bool
    execution_key: str
    audit_id: str | None = None
    reason: str = ""


class AutonomousBatchAudit:
    """Postgres-backed autonomous batch audit writer.

    The audit table is intentionally in the control schema because it is
    coordinator state. If it is unavailable, reservation fails closed.
    """

    def __init__(self, state_dir: Path | None = None, *, docker: str = "docker"):
        self.state_dir = state_dir or config.STATE_DIR
        self.node_id = get_node_id(self.state_dir)
        self.harness = config.HARNESS
        self.docker = resolve_docker(docker)
        self.control_sql = ControlSqlClient(docker=self.docker)

    def reserve(
        self,
        *,
        project: str,
        injection: dict[str, Any],
        fencing_token: int | None,
        confidence: float,
        age_minutes: float,
        dry_run: bool,
    ) -> AuditReservation:
        key = execution_key(project, injection)
        status = "dry_run" if dry_run else "reserved"
        payload = {
            "injection": injection,
            "policy": {
                "min_confidence": 0.95,
                "min_age_minutes": 30,
                "execution_key_version": EXECUTION_KEY_VERSION,
            },
        }
        sql = f"""
        INSERT INTO control.autonomous_batch_execution_audit (
          execution_key, project, insight_id, mode, node_id, harness,
          fencing_token, status, dry_run, confidence, age_minutes, payload
        )
        VALUES (
          {_sql_literal(key)},
          {_sql_literal(project)},
          {_sql_literal(injection.get("insight_id", ""))},
          {_sql_literal(injection.get("mode", ""))},
          {_sql_literal(self.node_id)},
          {_sql_literal(self.harness)},
          {"NULL" if fencing_token is None else int(fencing_token)},
          {_sql_literal(status)},
          {"true" if dry_run else "false"},
          {float(confidence)},
          {float(age_minutes)},
          {_jsonb_literal(payload)}
        )
        ON CONFLICT (execution_key) WHERE status IN ('reserved', 'executed')
        DO NOTHING
        RETURNING id::text;
        """
        try:
            out = self._psql(sql)
        except Exception as exc:  # noqa: BLE001 - execution must fail closed
            return AuditReservation(False, dry_run, key, reason=f"audit_unavailable: {exc}")

        audit_id = out.strip().splitlines()[-1] if out.strip() else None
        if dry_run:
            return AuditReservation(False, True, key, audit_id=audit_id, reason="dry_run")
        if audit_id:
            return AuditReservation(True, False, key, audit_id=audit_id, reason="reserved")
        return AuditReservation(False, False, key, reason="duplicate_execution_key")

    def mark_executed(self, audit_id: str, payload: dict[str, Any] | None = None) -> None:
        self._mark(audit_id, "executed", payload or {})

    def mark_failed(self, audit_id: str, error: str) -> None:
        self._mark(audit_id, "failed", {"error": error[:500]})

    def _mark(self, audit_id: str, status: str, payload: dict[str, Any]) -> None:
        sql = f"""
        UPDATE control.autonomous_batch_execution_audit
           SET status = {_sql_literal(status)},
               finished_at = now(),
               payload = payload || {_jsonb_literal(payload)}
         WHERE id = {_sql_literal(audit_id)}::uuid;
        """
        self._psql(sql)

    def _psql(self, sql: str) -> str:
        return self.control_sql.psql(sql)
