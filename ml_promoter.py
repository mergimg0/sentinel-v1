"""Lease-fenced promotion of reduced ML weights into Sentinel compatibility files."""

from __future__ import annotations

import json
import math
import os
import shutil
from pathlib import Path
from typing import Any

import config
from ml_reducer import SharedEventClient, atomic_write_json, atomic_write_text, sha256_json, utc_now
from node_identity import get_node_id

PROMOTER_SCHEMA_VERSION = 1


class MLPromotionError(RuntimeError):
    pass


class MLPromoter:
    """Promote reducer output into files read by existing Sentinel code."""

    def __init__(self, state_dir: Path | None = None, *, client: SharedEventClient | None = None):
        self.state_dir = state_dir or config.STATE_DIR
        self.client = client or SharedEventClient()
        self.node_id = get_node_id(self.state_dir)
        self.ml_dir = self.state_dir / "materialized" / "ml"

    def run_once(self, *, fencing_token: int | None = None) -> dict[str, Any]:
        snapshot_path = self.ml_dir / "snapshot.json"
        weights_path = self.ml_dir / "meta_weights.json"
        orbit_path = self.ml_dir / "meta_orbit.jsonl"

        if not snapshot_path.exists() or not weights_path.exists():
            raise MLPromotionError("missing reducer snapshot or materialized weights")

        snapshot = json.loads(snapshot_path.read_text())
        if int(snapshot.get("schema_version", 0)) > PROMOTER_SCHEMA_VERSION:
            raise MLPromotionError("reducer snapshot schema is newer than promoter")

        weights = json.loads(weights_path.read_text())
        self._validate_weights(weights)

        target_weights_path = self.state_dir / "meta_weights.json"
        target_orbit_path = self.state_dir / "meta_orbit.jsonl"
        before_hash = self._file_hash(target_weights_path)
        after_hash = sha256_json(weights)
        generated_at = utc_now()
        changed = before_hash != after_hash
        backups: dict[str, str] = {}

        if changed:
            if target_weights_path.exists():
                backups["meta_weights"] = self._backup(target_weights_path, generated_at)
            atomic_write_json(target_weights_path, weights)

            if orbit_path.exists():
                if target_orbit_path.exists():
                    backups["meta_orbit"] = self._backup(target_orbit_path, generated_at)
                atomic_write_text(target_orbit_path, orbit_path.read_text())

        manifest = {
            "schema_version": PROMOTER_SCHEMA_VERSION,
            "generated_at": generated_at,
            "origin_node": self.node_id,
            "worker_unit": "meta_weight.promoter",
            "fencing_token": fencing_token,
            "snapshot_hash": snapshot.get("snapshot_hash"),
            "before_hash": before_hash,
            "after_hash": after_hash,
            "promoted": changed,
            "reason": "changed" if changed else "unchanged",
            "backups": backups,
            "target": str(target_weights_path),
        }
        manifest["manifest_hash"] = sha256_json(manifest)

        manifest_path = self.ml_dir / "promotion_manifest.json"
        atomic_write_json(manifest_path, manifest)
        self._write_artifact(manifest, manifest_path)
        return manifest

    def _validate_weights(self, weights: dict[str, Any]) -> None:
        if not isinstance(weights, dict):
            raise MLPromotionError("weights must be an object")
        missing = [mode for mode in config.MODES if mode not in weights]
        if missing:
            raise MLPromotionError(f"weights missing modes: {', '.join(missing)}")

        numeric: dict[str, float] = {}
        for mode in config.MODES:
            try:
                value = float(weights[mode])
            except (TypeError, ValueError) as exc:
                raise MLPromotionError(f"weight is not numeric for {mode}") from exc
            if not math.isfinite(value) or value < 0:
                raise MLPromotionError(f"weight is invalid for {mode}")
            numeric[mode] = value

        total = sum(numeric.values())
        if abs(total - 1.0) > 0.000001:
            raise MLPromotionError(f"weights must sum to 1.0, got {total}")

        floor = float(getattr(config, "GRPO_WEIGHT_FLOOR", 0.0) or 0.0)
        if floor > 0 and floor * len(config.MODES) < 1.0:
            below_floor = [mode for mode, value in numeric.items() if value + 0.000001 < floor]
            if below_floor:
                raise MLPromotionError(f"weights below floor: {', '.join(below_floor)}")

    @staticmethod
    def _file_hash(path: Path) -> str | None:
        if not path.exists():
            return None
        try:
            return sha256_json(json.loads(path.read_text()))
        except json.JSONDecodeError:
            return sha256_json(path.read_text())

    @staticmethod
    def _backup(path: Path, ts: str) -> str:
        backup = path.with_name(f"{path.name}.bak.{ts.replace(':', '').replace('-', '')}")
        shutil.copy2(path, backup)
        return str(backup)

    def _write_artifact(self, manifest: dict[str, Any], manifest_path: Path) -> None:
        self.client.insert_artifact_event(
            origin_node=self.node_id,
            event_type="ml.promoter.promotion",
            payload={
                "worker_unit": "meta_weight.promoter",
                "manifest_hash": manifest["manifest_hash"],
                "snapshot_hash": manifest.get("snapshot_hash"),
                "fencing_token": manifest.get("fencing_token"),
                "promoted": manifest["promoted"],
                "reason": manifest["reason"],
                "artifact_uri": str(manifest_path),
            },
            content_hash=f"ml.promoter.promotion:{manifest['manifest_hash']}",
            artifact_uri=str(manifest_path),
            artifact_hash=manifest["manifest_hash"],
            artifact_bytes=manifest_path.stat().st_size,
        )

