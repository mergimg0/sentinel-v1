import json

import pytest

import config
from ml_promoter import MLPromotionError, MLPromoter
from ml_reducer import MLReducer, normalize_weights


class FakeClient:
    def __init__(self, *, grpo=None, meta=None, unknown=None):
        self.grpo = grpo or []
        self.meta = meta or []
        self.unknown = unknown or [
            {"table": "grpo_events", "count": 0},
            {"table": "meta_weight_events", "count": 0},
        ]
        self.artifacts = []

    def query_json_rows(self, sql):
        if "FROM grpo_events" in sql and "schema_version <> 1" not in sql:
            return list(self.grpo)
        if "FROM meta_weight_events" in sql and "schema_version <> 1" not in sql:
            return list(self.meta)
        return list(self.unknown)

    def insert_artifact_event(self, **kwargs):
        self.artifacts.append(kwargs)


def _weights(value=1.0):
    return normalize_weights({mode: value for mode in config.MODES}, floor=config.GRPO_WEIGHT_FLOOR)


def test_reducer_uses_latest_meta_weights_and_writes_materialized_outputs(tmp_path, monkeypatch):
    monkeypatch.setenv("SENTINEL_NODE_ID", "m5")
    weights = _weights()
    client = FakeClient(
        grpo=[
            {
                "id": "1",
                "origin_node": "intel",
                "event_ts": "2026-05-07 10:00:00+00",
                "schema_version": 1,
                "event_type": "grpo.orbit",
                "mode": config.MODES[0],
                "payload": {"evaluator": 0.4},
                "content_hash": "same",
                "reward": 0.4,
                "scope": "mode",
            },
            {
                "id": "2",
                "origin_node": "intel",
                "event_ts": "2026-05-07 10:01:00+00",
                "schema_version": 1,
                "event_type": "grpo.orbit",
                "mode": config.MODES[0],
                "payload": {"evaluator": 0.9},
                "content_hash": "same",
                "reward": 0.9,
                "scope": "mode",
            },
        ],
        meta=[
            {
                "id": "3",
                "origin_node": "m5",
                "event_ts": "2026-05-07 10:02:00+00",
                "schema_version": 1,
                "event_type": "meta_weights.save",
                "mode": config.MODES[0],
                "payload": {"weights": weights},
                "content_hash": "weights",
                "weight_key": config.MODES[0],
                "weight_delta": weights[config.MODES[0]],
            }
        ],
    )

    snapshot = MLReducer(tmp_path, client=client).run_once(fencing_token=22)

    assert snapshot["fencing_token"] == 22
    assert snapshot["event_counts"]["grpo_events"] == 1
    assert snapshot["weights"] == weights
    assert (tmp_path / "materialized" / "ml" / "snapshot.json").exists()
    assert json.loads((tmp_path / "materialized" / "meta_weights.json").read_text()) == weights
    assert client.artifacts[0]["event_type"] == "ml.reducer.snapshot"


def test_reducer_records_unknown_schema_counts(tmp_path):
    client = FakeClient(unknown=[{"table": "grpo_events", "count": 2}, {"table": "meta_weight_events", "count": 1}])
    snapshot = MLReducer(tmp_path, client=client).run_once()
    assert snapshot["event_counts"]["skipped_unknown_schema"] == {
        "grpo_events": 2,
        "meta_weight_events": 1,
    }


def test_promoter_rejects_invalid_weight_sum(tmp_path):
    ml_dir = tmp_path / "materialized" / "ml"
    ml_dir.mkdir(parents=True)
    (ml_dir / "snapshot.json").write_text(json.dumps({"schema_version": 1, "snapshot_hash": "abc"}))
    invalid = {mode: 0.01 for mode in config.MODES}
    (ml_dir / "meta_weights.json").write_text(json.dumps(invalid))

    with pytest.raises(MLPromotionError):
        MLPromoter(tmp_path, client=FakeClient()).run_once(fencing_token=23)


def test_promoter_writes_backup_and_atomic_replacement(tmp_path):
    ml_dir = tmp_path / "materialized" / "ml"
    ml_dir.mkdir(parents=True)
    weights = _weights()
    old = normalize_weights({mode: index + 1 for index, mode in enumerate(config.MODES)}, floor=config.GRPO_WEIGHT_FLOOR)
    (ml_dir / "snapshot.json").write_text(json.dumps({"schema_version": 1, "snapshot_hash": "abc"}))
    (ml_dir / "meta_weights.json").write_text(json.dumps(weights))
    (ml_dir / "meta_orbit.jsonl").write_text(json.dumps({"evaluator": 1.0, "weights": weights}) + "\n")
    (tmp_path / "meta_weights.json").write_text(json.dumps(old))

    client = FakeClient()
    manifest = MLPromoter(tmp_path, client=client).run_once(fencing_token=24)

    assert manifest["promoted"] is True
    assert manifest["fencing_token"] == 24
    assert json.loads((tmp_path / "meta_weights.json").read_text()) == weights
    assert "meta_weights" in manifest["backups"]
    assert client.artifacts[0]["event_type"] == "ml.promoter.promotion"

