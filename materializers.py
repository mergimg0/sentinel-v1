"""Materializers for event-backed Sentinel compatibility files."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from control_sql import resolve_docker


class Materializer:
    """Rebuild local compatibility files from shared event tables."""

    def __init__(self, state_dir: Path, *, docker: str = "docker"):
        self.state_dir = state_dir
        self.docker = resolve_docker(docker)
        self.out_dir = state_dir / "materialized"
        self.out_dir.mkdir(parents=True, exist_ok=True)

    def _query_json_lines(self, sql: str) -> list[dict]:
        proc = subprocess.run(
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
                "-At",
                "-q",
            ],
            input=sql,
            text=True,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
        )
        rows: list[dict] = []
        for line in proc.stdout.splitlines():
            if not line.strip():
                continue
            rows.append(json.loads(line))
        return rows

    def _atomic_jsonl(self, path: Path, rows: list[dict]) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
        tmp.replace(path)
        return path

    def _atomic_json(self, path: Path, payload: dict) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        tmp.replace(path)
        return path

    def materialize_context_library(self) -> Path:
        rows = self._query_json_lines(
            """
            SELECT jsonb_build_object(
              'origin_node', origin_node,
              'event_ts', event_ts,
              'mode', mode,
              'project', project,
              'content', content,
              'payload', payload
            )
            FROM context_library_events
            ORDER BY event_ts, id;
            """
        )
        path = self.out_dir / "context_library.jsonl"
        return self._atomic_jsonl(path, rows)

    def materialize_learning_events(self) -> Path:
        rows = self._query_json_lines(
            """
            SELECT jsonb_build_object(
              'origin_node', origin_node,
              'event_ts', event_ts,
              'mode', mode,
              'project', project,
              'session_id', session_id,
              'event_type', event_type,
              'payload', payload,
              'content_hash', content_hash
            )
            FROM learning_events
            ORDER BY event_ts, id;
            """
        )
        return self._atomic_jsonl(self.out_dir / "learning_events.jsonl", rows)

    def materialize_grpo_events(self) -> Path:
        rows = self._query_json_lines(
            """
            SELECT jsonb_build_object(
              'origin_node', origin_node,
              'event_ts', event_ts,
              'mode', mode,
              'project', project,
              'reward', reward,
              'scope', scope,
              'payload', payload
            )
            FROM grpo_events
            ORDER BY event_ts, id;
            """
        )
        return self._atomic_jsonl(self.out_dir / "grpo_events.jsonl", rows)

    def materialize_meta_weights(self) -> Path:
        rows = self._query_json_lines(
            """
            SELECT jsonb_build_object(
              'origin_node', origin_node,
              'event_ts', event_ts,
              'mode', mode,
              'project', project,
              'event_type', event_type,
              'weight_key', weight_key,
              'weight_delta', weight_delta,
              'payload', payload,
              'content_hash', content_hash
            )
            FROM meta_weight_events
            ORDER BY event_ts, id;
            """
        )
        self._atomic_jsonl(self.out_dir / "meta_weight_events.jsonl", rows)
        weights: dict[str, float] = {}
        for row in rows:
            payload = row.get("payload") or {}
            if isinstance(payload.get("weights"), dict):
                for key, value in payload["weights"].items():
                    try:
                        weights[str(key)] = float(value)
                    except (TypeError, ValueError):
                        continue
            key = row.get("weight_key")
            if key and row.get("weight_delta") is not None:
                try:
                    weights[str(key)] = float(row["weight_delta"])
                except (TypeError, ValueError):
                    continue
        return self._atomic_json(self.out_dir / "meta_weights.json", weights)

    def materialize_artifact_manifest(self) -> Path:
        rows = self._query_json_lines(
            """
            SELECT jsonb_build_object(
              'origin_node', origin_node,
              'event_ts', event_ts,
              'mode', mode,
              'project', project,
              'session_id', session_id,
              'event_type', event_type,
              'artifact_uri', artifact_uri,
              'artifact_hash', artifact_hash,
              'artifact_bytes', artifact_bytes,
              'payload', payload,
              'content_hash', content_hash
            )
            FROM artifact_events
            ORDER BY event_ts, id;
            """
        )
        return self._atomic_jsonl(self.out_dir / "artifact_manifest.jsonl", rows)

    def materialize_all(self) -> dict[str, str]:
        paths = {
            "context_library": self.materialize_context_library(),
            "learning_events": self.materialize_learning_events(),
            "grpo_events": self.materialize_grpo_events(),
            "meta_weights": self.materialize_meta_weights(),
            "artifact_manifest": self.materialize_artifact_manifest(),
        }
        return {key: str(path) for key, path in paths.items()}
