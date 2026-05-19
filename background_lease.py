"""Background lease client for Sentinel side-effect ownership."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from background_policy import BackgroundPolicy, load_background_policy
from control_sql import ControlSqlClient

logger = logging.getLogger("sentinel.background_lease")


def _sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    text = str(value)
    return "'" + text.replace("'", "''") + "'"


def _json_literal(value: Any) -> str:
    return _sql_literal(json.dumps(value or {}, sort_keys=True, default=str)) + "::jsonb"


@dataclass(frozen=True)
class LeaseResult:
    acquired: bool
    unit_id: str
    owner_node: str | None = None
    owner_harness: str | None = None
    fencing_token: int | None = None
    lease_state: str | None = None
    expires_at: str | None = None
    message: str = ""

    @property
    def standby(self) -> bool:
        return not self.acquired


class CoordinatorBackend(Protocol):
    def acquire(self, unit_id: str, reason: str, metadata: dict[str, Any] | None = None) -> LeaseResult:
        ...

    def heartbeat(self, lease: LeaseResult) -> bool:
        ...

    def release(self, lease: LeaseResult, reason: str = "") -> bool:
        ...

    def record_job_run(
        self,
        unit_id: str,
        fencing_token: int | None,
        status: str,
        payload: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> str:
        ...


class PostgresCoordinatorBackend:
    """Postgres coordinator accessed through the local Postgres container's psql.

    This avoids host-level Python package drift across Intel and Apple Silicon.
    The daemon shells into the local Postgres container, and that container
    reaches the coordinator service identity over Tailscale.
    """

    def __init__(self, policy: BackgroundPolicy):
        self.policy = policy
        self.sql = ControlSqlClient(policy)

    def _psql(self, sql: str, timeout: int = 8) -> str:
        self.sql.timeout = timeout
        return self.sql.psql(sql, field_separator="\t").strip()

    def acquire(self, unit_id: str, reason: str, metadata: dict[str, Any] | None = None) -> LeaseResult:
        sql = (
            "SELECT acquired, unit_id, owner_node, owner_harness, fencing_token, "
            "lease_state, expires_at, message FROM control.acquire_lease("
            f"{_sql_literal(unit_id)}, {_sql_literal(self.policy.node_id)}, "
            f"{_sql_literal(self.policy.harness)}, {_sql_literal(reason)}, "
            f"{_json_literal(metadata)});"
        )
        try:
            line = self._psql(sql)
        except Exception as exc:  # noqa: BLE001 - fail closed for ownership
            logger.warning("lease acquire failed closed for %s: %s", unit_id, exc)
            return LeaseResult(False, unit_id, message=f"coordinator_unreachable: {exc}")
        return _parse_lease_row(line, unit_id)

    def heartbeat(self, lease: LeaseResult) -> bool:
        if not lease.acquired or lease.fencing_token is None:
            return False
        sql = (
            "SELECT control.heartbeat_lease("
            f"{_sql_literal(lease.unit_id)}, {_sql_literal(self.policy.node_id)}, "
            f"{_sql_literal(self.policy.harness)}, {int(lease.fencing_token)});"
        )
        try:
            return self._psql(sql).splitlines()[-1:] == ["t"]
        except Exception as exc:  # noqa: BLE001
            logger.warning("lease heartbeat failed for %s: %s", lease.unit_id, exc)
            return False

    def release(self, lease: LeaseResult, reason: str = "") -> bool:
        if not lease.acquired or lease.fencing_token is None:
            return False
        sql = (
            "SELECT control.release_lease("
            f"{_sql_literal(lease.unit_id)}, {_sql_literal(self.policy.node_id)}, "
            f"{_sql_literal(self.policy.harness)}, {int(lease.fencing_token)}, "
            f"{_sql_literal(reason)});"
        )
        try:
            return self._psql(sql).splitlines()[-1:] == ["t"]
        except Exception as exc:  # noqa: BLE001
            logger.warning("lease release failed for %s: %s", lease.unit_id, exc)
            return False

    def record_job_run(
        self,
        unit_id: str,
        fencing_token: int | None,
        status: str,
        payload: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> str:
        token_sql = "NULL" if fencing_token is None else str(int(fencing_token))
        sql = (
            "SELECT control.record_job_run("
            f"{_sql_literal(unit_id)}, {_sql_literal(self.policy.node_id)}, "
            f"{_sql_literal(self.policy.harness)}, {token_sql}, "
            f"{_sql_literal(status)}, {_json_literal(payload)}, {_sql_literal(error)});"
        )
        try:
            out = self._psql(sql)
            return out.splitlines()[-1] if out else "unknown"
        except Exception as exc:  # noqa: BLE001
            logger.warning("job_run write failed for %s: %s", unit_id, exc)
            return "write_failed"


class UnsupportedCoordinatorBackend:
    def __init__(self, policy: BackgroundPolicy):
        self.policy = policy

    def acquire(self, unit_id: str, reason: str, metadata: dict[str, Any] | None = None) -> LeaseResult:
        return LeaseResult(False, unit_id, message=f"unsupported coordinator backend: {self.policy.coordinator.type}")

    def heartbeat(self, lease: LeaseResult) -> bool:
        return False

    def release(self, lease: LeaseResult, reason: str = "") -> bool:
        return False

    def record_job_run(
        self,
        unit_id: str,
        fencing_token: int | None,
        status: str,
        payload: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> str:
        return "write_failed"


def make_backend(policy: BackgroundPolicy | None = None) -> CoordinatorBackend:
    policy = policy or load_background_policy()
    if not policy.enabled:
        return UnsupportedCoordinatorBackend(policy)
    if policy.coordinator.type == "postgres":
        return PostgresCoordinatorBackend(policy)
    return UnsupportedCoordinatorBackend(policy)


class LeaseGuard:
    def __init__(
        self,
        unit_id: str,
        reason: str,
        *,
        backend: CoordinatorBackend | None = None,
        metadata: dict[str, Any] | None = None,
        release_on_exit: bool = False,
    ):
        self.unit_id = unit_id
        self.reason = reason
        self.backend = backend or make_backend()
        self.metadata = metadata or {}
        self.release_on_exit = release_on_exit
        self.lease = LeaseResult(False, unit_id, message="not acquired")

    def __enter__(self) -> LeaseResult:
        metadata = {
            **self.metadata,
            "acquired_at_client": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        self.lease = self.backend.acquire(self.unit_id, self.reason, metadata)
        if self.lease.acquired:
            self.backend.record_job_run(
                self.unit_id,
                self.lease.fencing_token,
                "started",
                {"reason": self.reason},
            )
        return self.lease

    def __exit__(self, exc_type, exc, _tb) -> bool:
        if self.lease.acquired:
            if exc_type is None:
                self.backend.record_job_run(
                    self.unit_id,
                    self.lease.fencing_token,
                    "succeeded",
                    {"reason": self.reason},
                )
                self.backend.heartbeat(self.lease)
            else:
                self.backend.record_job_run(
                    self.unit_id,
                    self.lease.fencing_token,
                    "failed",
                    {"reason": self.reason},
                    str(exc),
                )
            if self.release_on_exit:
                self.backend.release(self.lease, reason=self.reason)
        return False


def _parse_lease_row(line: str, unit_id: str) -> LeaseResult:
    if not line:
        return LeaseResult(False, unit_id, message="empty coordinator response")
    fields = line.split("\t")
    fields += [""] * (8 - len(fields))
    acquired, row_unit, owner_node, owner_harness, token, state, expires_at, message = fields[:8]
    parsed_token: int | None
    try:
        parsed_token = int(token) if token else None
    except ValueError:
        parsed_token = None
    return LeaseResult(
        acquired=acquired == "t",
        unit_id=row_unit or unit_id,
        owner_node=owner_node or None,
        owner_harness=owner_harness or None,
        fencing_token=parsed_token,
        lease_state=state or None,
        expires_at=expires_at or None,
        message=message or "",
    )
