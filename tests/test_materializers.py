import json
import subprocess

from materializers import Materializer
from meta_grpo import MetaGRPO
from state import StateManager


def test_materializers_write_deterministic_files(monkeypatch, tmp_path):
    def fake_run(cmd, **kwargs):
        sql = kwargs["input"]
        if "FROM context_library_events" in sql:
            out = json.dumps({"event_ts": "1", "content": "ctx"}) + "\n"
        elif "FROM learning_events" in sql:
            out = json.dumps({"event_ts": "2", "payload": {"content": "learn"}}) + "\n"
        elif "FROM grpo_events" in sql:
            out = json.dumps({"event_ts": "3", "reward": 0.4}) + "\n"
        elif "FROM meta_weight_events" in sql:
            out = "\n".join(
                [
                    json.dumps({"event_ts": "4", "payload": {"weights": {"prompt_forge": 0.5}}, "weight_key": None}),
                    json.dumps({"event_ts": "5", "payload": {}, "weight_key": "orange_team", "weight_delta": 0.25}),
                ]
            ) + "\n"
        elif "FROM artifact_events" in sql:
            out = json.dumps({"event_ts": "6", "artifact_uri": "file://artifact"}) + "\n"
        else:
            out = ""
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr("materializers.subprocess.run", fake_run)

    paths = Materializer(tmp_path).materialize_all()

    assert json.loads((tmp_path / "materialized" / "context_library.jsonl").read_text())["content"] == "ctx"
    assert json.loads((tmp_path / "materialized" / "learning_events.jsonl").read_text())["payload"]["content"] == "learn"
    assert json.loads((tmp_path / "materialized" / "grpo_events.jsonl").read_text())["reward"] == 0.4
    assert json.loads((tmp_path / "materialized" / "artifact_manifest.jsonl").read_text())["artifact_uri"] == "file://artifact"
    assert json.loads((tmp_path / "materialized" / "meta_weights.json").read_text()) == {
        "orange_team": 0.25,
        "prompt_forge": 0.5,
    }
    assert sorted(paths) == [
        "artifact_manifest",
        "context_library",
        "grpo_events",
        "learning_events",
        "meta_weights",
    ]


def test_meta_grpo_reads_materialized_meta_weights_first(tmp_path):
    state = StateManager(state_dir=tmp_path)
    (tmp_path / "meta_weights.json").write_text(json.dumps({"prompt_forge": 0.1}))
    materialized = tmp_path / "materialized" / "meta_weights.json"
    materialized.parent.mkdir(parents=True, exist_ok=True)
    materialized.write_text(json.dumps({"prompt_forge": 0.7}))

    assert MetaGRPO(state).load_meta_weights() == {"prompt_forge": 0.7}
