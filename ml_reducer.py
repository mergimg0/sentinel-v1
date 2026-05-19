"""M5-owned reducer for replicated Sentinel ML event state."""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config
from node_identity import get_node_id

REDUCER_SCHEMA_VERSION = 1


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    return "'" + str(value).replace("'", "''") + "'"


def _jsonb_literal(value: Any) -> str:
    return _sql_literal(json.dumps(value, sort_keys=True, default=str)) + "::jsonb"


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def atomic_write_json(path: Path, value: Any) -> None:
    atomic_write_text(path, json.dumps(value, indent=2, sort_keys=True) + "\n")


def normalize_weights(raw: dict[str, float] | None, *, floor: float | None = None) -> dict[str, float]:
    modes = list(config.MODES)
    if not modes:
        return {}

    clean: dict[str, float] = {}
    for mode in modes:
        value = 0.0
        if raw and mode in raw:
            try:
                value = float(raw[mode])
            except (TypeError, ValueError):
                value = 0.0
        if not math.isfinite(value) or value < 0:
            value = 0.0
        clean[mode] = value

    total = sum(clean.values())
    if total <= 0:
        clean = {mode: 1.0 for mode in modes}
        total = float(len(modes))

    normalized = {mode: clean[mode] / total for mode in modes}
    if floor is None or floor <= 0:
        return normalized

    usable_floor = float(floor)
    if usable_floor * len(modes) >= 1.0:
        return normalized

    remainder = 1.0 - usable_floor * len(modes)
    return {mode: usable_floor + normalized[mode] * remainder for mode in modes}


class SharedEventClient:
    """Minimal Postgres event-table client using the local Docker psql path."""

    def __init__(self, *, container: str = "continuous-claude-postgres"):
        self.container = container

    def _psql(self, sql: str, *, timeout: int = 20) -> str:
        proc = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                self.container,
                "psql",
                "-U",
                "claude",
                "-d",
                "continuous_claude",
                "-At",
                "-q",
                "-v",
                "ON_ERROR_STOP=1",
            ],
            input=sql,
            text=True,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
        return proc.stdout

    def query_json_rows(self, sql: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for line in self._psql(sql).splitlines():
            if line.strip():
                rows.append(json.loads(line))
        return rows

    def insert_artifact_event(
        self,
        *,
        origin_node: str,
        event_type: str,
        payload: dict[str, Any],
        content_hash: str,
        artifact_uri: str,
        artifact_hash: str,
        artifact_bytes: int,
    ) -> None:
        sql = f"""
        INSERT INTO artifact_events (
          origin_node, event_ts, event_type, project, session_id, mode,
          payload, content_hash, artifact_uri, artifact_hash, artifact_bytes
        )
        VALUES (
          {_sql_literal(origin_node)}, now(), {_sql_literal(event_type)}, '', '', '',
          {_jsonb_literal(payload)}, {_sql_literal(content_hash)}, {_sql_literal(artifact_uri)},
          {_sql_literal(artifact_hash)}, {int(artifact_bytes)}
        )
        ON CONFLICT DO NOTHING;
        """
        self._psql(sql)


class MLReducer:
    """Reduce append-only ML events into deterministic local compatibility state."""

    def __init__(self, state_dir: Path | None = None, *, client: SharedEventClient | None = None):
        self.state_dir = state_dir or config.STATE_DIR
        self.client = client or SharedEventClient()
        self.node_id = get_node_id(self.state_dir)
        self.materialized_dir = self.state_dir / "materialized"
        self.ml_dir = self.materialized_dir / "ml"

    def run_once(self, *, fencing_token: int | None = None) -> dict[str, Any]:
        generated_at = utc_now()
        grpo_events = self._dedupe(self._load_grpo_events())
        meta_events = self._dedupe(self._load_meta_weight_events())
        skipped_unknown_schema = self._load_unknown_schema_counts()

        summary = self._summarize_grpo(grpo_events)
        latest_weights, orbit_entries = self._summarize_meta_weights(meta_events)
        weights = latest_weights or self._weights_from_rewards(summary["modes"])
        weights = normalize_weights(weights, floor=getattr(config, "GRPO_WEIGHT_FLOOR", 0.0))

        source_window = self._source_window(grpo_events + meta_events)
        source_hash = sha256_json(
            {
                "grpo": [self._event_fingerprint(row) for row in grpo_events],
                "meta": [self._event_fingerprint(row) for row in meta_events],
            }
        )

        snapshot = {
            "schema_version": REDUCER_SCHEMA_VERSION,
            "generated_at": generated_at,
            "origin_node": self.node_id,
            "worker_unit": "meta_grpo.reducer",
            "fencing_token": fencing_token,
            "source_hash": source_hash,
            "source_window": source_window,
            "event_counts": {
                "grpo_events": len(grpo_events),
                "meta_weight_events": len(meta_events),
                "skipped_unknown_schema": skipped_unknown_schema,
            },
            "origin_counts": summary["origin_counts"],
            "reward_summary": summary,
            "meta_orbit_count": len(orbit_entries),
            "weights": weights,
        }
        snapshot["snapshot_hash"] = sha256_json(snapshot)

        self._write_outputs(snapshot, grpo_events, weights, orbit_entries)
        self._write_artifact(snapshot)
        return snapshot

    def _load_grpo_events(self) -> list[dict[str, Any]]:
        return self.client.query_json_rows(
            """
            SELECT jsonb_build_object(
              'id', id::text,
              'origin_node', origin_node,
              'event_ts', event_ts::text,
              'schema_version', schema_version,
              'event_type', event_type,
              'project', coalesce(project, ''),
              'session_id', coalesce(session_id, ''),
              'mode', coalesce(mode, ''),
              'payload', payload,
              'content_hash', coalesce(content_hash, ''),
              'reward', reward,
              'scope', scope
            )
            FROM grpo_events
            WHERE schema_version = 1
            ORDER BY event_ts, id;
            """
        )

    def _load_meta_weight_events(self) -> list[dict[str, Any]]:
        return self.client.query_json_rows(
            """
            SELECT jsonb_build_object(
              'id', id::text,
              'origin_node', origin_node,
              'event_ts', event_ts::text,
              'schema_version', schema_version,
              'event_type', event_type,
              'project', coalesce(project, ''),
              'session_id', coalesce(session_id, ''),
              'mode', coalesce(mode, ''),
              'payload', payload,
              'content_hash', coalesce(content_hash, ''),
              'weight_key', weight_key,
              'weight_delta', weight_delta
            )
            FROM meta_weight_events
            WHERE schema_version = 1
            ORDER BY event_ts, id;
            """
        )

    def _load_unknown_schema_counts(self) -> dict[str, int]:
        rows = self.client.query_json_rows(
            """
            SELECT jsonb_build_object('table', table_name, 'count', event_count)
            FROM (
              SELECT 'grpo_events' AS table_name, count(*)::int AS event_count
              FROM grpo_events
              WHERE schema_version <> 1
              UNION ALL
              SELECT 'meta_weight_events' AS table_name, count(*)::int AS event_count
              FROM meta_weight_events
              WHERE schema_version <> 1
            ) counts
            ORDER BY table_name;
            """
        )
        return {str(row["table"]): int(row["count"]) for row in rows}

    @staticmethod
    def _dedupe(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[str] = set()
        deduped: list[dict[str, Any]] = []
        for row in rows:
            key = str(row.get("content_hash") or row.get("id") or sha256_json(row))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(row)
        return deduped

    @staticmethod
    def _event_fingerprint(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row.get("id"),
            "origin_node": row.get("origin_node"),
            "event_ts": row.get("event_ts"),
            "content_hash": row.get("content_hash"),
        }

    def _summarize_grpo(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        origin_counts = Counter(str(row.get("origin_node") or "unknown") for row in events)
        per_mode: dict[str, dict[str, Any]] = {
            mode: {"count": 0, "reward_sum": 0.0, "avg_reward": None, "min_reward": None, "max_reward": None}
            for mode in config.MODES
        }

        for row in events:
            payload = row.get("payload") or {}
            mode = str(row.get("mode") or payload.get("mode") or "")
            if mode not in per_mode:
                continue
            reward = self._coerce_reward(row.get("reward"))
            if reward is None:
                reward = self._coerce_reward(payload.get("reward"))
            if reward is None:
                reward = self._coerce_reward(payload.get("evaluator"))
            if reward is None:
                continue
            stats = per_mode[mode]
            stats["count"] += 1
            stats["reward_sum"] += reward
            stats["min_reward"] = reward if stats["min_reward"] is None else min(stats["min_reward"], reward)
            stats["max_reward"] = reward if stats["max_reward"] is None else max(stats["max_reward"], reward)

        for stats in per_mode.values():
            if stats["count"]:
                stats["avg_reward"] = stats["reward_sum"] / stats["count"]
            stats["reward_sum"] = round(float(stats["reward_sum"]), 8)
            if stats["avg_reward"] is not None:
                stats["avg_reward"] = round(float(stats["avg_reward"]), 8)

        return {
            "event_count": len(events),
            "origin_counts": dict(sorted(origin_counts.items())),
            "modes": per_mode,
        }

    @staticmethod
    def _coerce_reward(value: Any) -> float | None:
        if value is None:
            return None
        try:
            reward = float(value)
        except (TypeError, ValueError):
            return None
        return reward if math.isfinite(reward) else None

    def _summarize_meta_weights(
        self,
        events: list[dict[str, Any]],
    ) -> tuple[dict[str, float] | None, list[dict[str, Any]]]:
        latest_weights: dict[str, float] | None = None
        incremental: dict[str, float] = {}
        orbit_entries: list[dict[str, Any]] = []

        for row in events:
            payload = row.get("payload") or {}
            payload_weights = payload.get("weights")
            if isinstance(payload_weights, dict):
                latest_weights = self._coerce_weight_map(payload_weights)

            key = row.get("weight_key") or payload.get("mode")
            value = row.get("weight_delta")
            if value is None:
                value = payload.get("value")
            if key in config.MODES and value is not None:
                try:
                    incremental[str(key)] = float(value)
                except (TypeError, ValueError):
                    pass

            evaluator = value if key == "meta_orbit" else payload.get("evaluator")
            if evaluator is not None:
                try:
                    orbit_entries.append(
                        {
                            "evaluator": float(evaluator),
                            "weights": payload_weights if isinstance(payload_weights, dict) else latest_weights or {},
                            "ts": row.get("event_ts"),
                            "origin_node": row.get("origin_node"),
                            "event_id": row.get("id"),
                        }
                    )
                except (TypeError, ValueError):
                    pass

        if latest_weights is None and incremental:
            latest_weights = incremental
        return latest_weights, orbit_entries

    @staticmethod
    def _coerce_weight_map(value: dict[str, Any]) -> dict[str, float]:
        weights: dict[str, float] = {}
        for mode, weight in value.items():
            if mode not in config.MODES:
                continue
            try:
                weights[mode] = float(weight)
            except (TypeError, ValueError):
                continue
        return weights

    def _weights_from_rewards(self, mode_summary: dict[str, dict[str, Any]]) -> dict[str, float]:
        scored: dict[str, float] = {}
        averages = [
            float(stats["avg_reward"])
            for stats in mode_summary.values()
            if stats.get("avg_reward") is not None
        ]
        if not averages:
            return {mode: 1.0 for mode in config.MODES}

        minimum = min(averages)
        for mode, stats in mode_summary.items():
            avg = stats.get("avg_reward")
            if avg is None:
                scored[mode] = 0.0
            else:
                scored[mode] = max(0.0, float(avg) - minimum) + 0.000001
        return scored

    @staticmethod
    def _source_window(events: list[dict[str, Any]]) -> dict[str, Any]:
        if not events:
            return {"first_event_ts": None, "last_event_ts": None, "last_event_id": None}
        ordered = sorted(events, key=lambda row: (str(row.get("event_ts") or ""), str(row.get("id") or "")))
        return {
            "first_event_ts": ordered[0].get("event_ts"),
            "last_event_ts": ordered[-1].get("event_ts"),
            "last_event_id": ordered[-1].get("id"),
        }

    def _write_outputs(
        self,
        snapshot: dict[str, Any],
        grpo_events: list[dict[str, Any]],
        weights: dict[str, float],
        orbit_entries: list[dict[str, Any]],
    ) -> None:
        atomic_write_json(self.ml_dir / "snapshot.json", snapshot)
        atomic_write_json(self.ml_dir / "meta_weights.json", weights)
        atomic_write_json(self.ml_dir / "grpo_summary.json", snapshot["reward_summary"])
        atomic_write_text(
            self.ml_dir / "meta_orbit.jsonl",
            "".join(json.dumps(row, sort_keys=True) + "\n" for row in orbit_entries),
        )

        atomic_write_json(self.materialized_dir / "meta_weights.json", weights)
        atomic_write_text(
            self.materialized_dir / "grpo_events.jsonl",
            "".join(json.dumps(row, sort_keys=True) + "\n" for row in grpo_events),
        )
        atomic_write_text(
            self.materialized_dir / "meta_orbit.jsonl",
            "".join(json.dumps(row, sort_keys=True) + "\n" for row in orbit_entries),
        )

    def _write_artifact(self, snapshot: dict[str, Any]) -> None:
        path = self.ml_dir / "snapshot.json"
        payload = {
            "worker_unit": "meta_grpo.reducer",
            "snapshot_hash": snapshot["snapshot_hash"],
            "fencing_token": snapshot.get("fencing_token"),
            "event_counts": snapshot["event_counts"],
            "source_window": snapshot["source_window"],
            "artifact_uri": str(path),
        }
        self.client.insert_artifact_event(
            origin_node=self.node_id,
            event_type="ml.reducer.snapshot",
            payload=payload,
            content_hash=f"ml.reducer.snapshot:{snapshot['snapshot_hash']}",
            artifact_uri=str(path),
            artifact_hash=snapshot["snapshot_hash"],
            artifact_bytes=path.stat().st_size,
        )

