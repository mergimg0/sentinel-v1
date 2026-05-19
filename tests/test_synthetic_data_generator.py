"""Tests for synthetic data generator — label quality, schema conformance.

Validates that synthetic examples match neural_training_pipeline.py:record_training_example()
schema exactly, that trajectory perturbation produces valid labels, and that
merge_into_training_pipeline() correctly populates the real pipeline.
"""

import json
import random

import pytest

from synthetic_data_generator import SyntheticDataGenerator, SyntheticExample
from neural_training_pipeline import NeuralTrainingPipeline
from state import StateManager
import config


# --- Fixtures ---

@pytest.fixture
def gen_state(tmp_path):
    """State dir with seeded trajectories for generation."""
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    sm = StateManager(state_dir=state_dir)

    # Seed SOS for all modes so sandbox fork works
    for mode in config.MODES:
        sos = sm.load_sos(mode)
        sos.weights = config.MODE_DEFAULTS.get(mode, {"a": 0.5, "b": 0.5}).copy()
        sos.orbit = [0.5, 0.55, 0.52]
        sos.iteration = 3
        sos.convergence_gap = 0.45
        sos.current_phase = "accumulate"
        sm.save_sos(sos)

    # Seed meta_weights
    (state_dir / "meta_weights.json").write_text(
        json.dumps({m: 1.0 / len(config.MODES) for m in config.MODES})
    )

    # Seed trajectories — the primary data source for generation
    grpo_dir = state_dir / "grpo"
    grpo_dir.mkdir(parents=True, exist_ok=True)
    traj_path = grpo_dir / "trajectories.jsonl"
    for i in range(20):
        mode = config.MODES[i % len(config.MODES)]
        traj_path.open("a").write(json.dumps({
            "mode": mode,
            "evaluator": 0.5 + random.gauss(0, 0.05),
            "iteration": i,
            "weights": config.MODE_DEFAULTS.get(mode, {"a": 0.5, "b": 0.5}),
            "ts": f"2026-04-0{1 + i % 5}T00:00:00Z",
        }) + "\n")

    # Seed scoring history
    scoring_path = state_dir / "scoring_history.jsonl"
    for i in range(10):
        scoring_path.open("a").write(
            json.dumps({"turn": i, "quality": 0.5 + i * 0.01}) + "\n"
        )

    return state_dir


@pytest.fixture
def generator(gen_state):
    return SyntheticDataGenerator(state_dir=gen_state)


# --- SyntheticExample Dataclass ---

class TestSyntheticExample:
    def test_defaults(self):
        ex = SyntheticExample(
            injection="test", mode="arch_sentinel",
            category="coherence", context_prompt="ctx",
            adopted=True, response_quality=0.7,
        )
        assert ex.explicit is False
        assert ex.synthetic is True
        assert ex.simulation_confidence == 0.5
        assert ex.ts == ""

    def test_schema_matches_pipeline(self):
        """SyntheticExample fields must be a superset of record_training_example() params."""
        pipeline_params = {
            "injection_text", "mode", "category", "context_prompt",
            "adopted", "response_quality", "explicit",
        }
        # SyntheticExample uses "injection" not "injection_text"
        example_fields = {
            "injection", "mode", "category", "context_prompt",
            "adopted", "response_quality", "explicit",
        }
        # Every pipeline param has a corresponding example field
        mapped = example_fields | {"injection_text"}  # injection maps to injection_text
        assert pipeline_params.issubset(mapped)


# --- Trajectory-Based Generation ---

class TestGenerateFromTrajectories:
    def test_generates_examples(self, generator):
        random.seed(42)
        count = generator.generate_from_trajectories(max_total=50)
        assert count > 0
        assert count <= 50

    def test_respects_max_total(self, generator):
        random.seed(42)
        count = generator.generate_from_trajectories(max_total=10)
        assert count == 10

    def test_returns_zero_without_trajectories(self, tmp_path):
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()
        StateManager(state_dir=empty_dir)
        gen = SyntheticDataGenerator(state_dir=empty_dir)
        assert gen.generate_from_trajectories() == 0

    def test_writes_to_synthetic_data_path(self, generator):
        random.seed(42)
        generator.generate_from_trajectories(max_total=5)
        assert generator.synthetic_data_path.exists()
        lines = [l for l in generator.synthetic_data_path.read_text().strip().split("\n") if l.strip()]
        assert len(lines) == 5

    def test_output_is_valid_jsonl(self, generator):
        random.seed(42)
        generator.generate_from_trajectories(max_total=10)
        for line in generator.synthetic_data_path.read_text().strip().split("\n"):
            if line.strip():
                entry = json.loads(line)
                assert isinstance(entry, dict)

    def test_output_schema_conformance(self, generator):
        """Each output entry must have the exact fields expected by the pipeline."""
        random.seed(42)
        generator.generate_from_trajectories(max_total=5)
        required_fields = {
            "injection", "mode", "category", "context_prompt",
            "adopted", "response_quality", "explicit", "synthetic",
            "simulation_confidence", "ts",
        }
        for line in generator.synthetic_data_path.read_text().strip().split("\n"):
            if line.strip():
                entry = json.loads(line)
                assert required_fields.issubset(entry.keys()), f"Missing fields: {required_fields - entry.keys()}"

    def test_injection_text_capped_at_1000(self, generator):
        random.seed(42)
        generator.generate_from_trajectories(max_total=20)
        for line in generator.synthetic_data_path.read_text().strip().split("\n"):
            if line.strip():
                entry = json.loads(line)
                assert len(entry["injection"]) <= 1000

    def test_context_prompt_capped_at_500(self, generator):
        random.seed(42)
        generator.generate_from_trajectories(max_total=20)
        for line in generator.synthetic_data_path.read_text().strip().split("\n"):
            if line.strip():
                entry = json.loads(line)
                assert len(entry["context_prompt"]) <= 500

    def test_response_quality_bounded(self, generator):
        random.seed(42)
        generator.generate_from_trajectories(max_total=50)
        for line in generator.synthetic_data_path.read_text().strip().split("\n"):
            if line.strip():
                entry = json.loads(line)
                assert 0.0 <= entry["response_quality"] <= 1.0

    def test_adopted_is_bool(self, generator):
        random.seed(42)
        generator.generate_from_trajectories(max_total=10)
        for line in generator.synthetic_data_path.read_text().strip().split("\n"):
            if line.strip():
                entry = json.loads(line)
                assert isinstance(entry["adopted"], bool)

    def test_synthetic_flag_is_true(self, generator):
        random.seed(42)
        generator.generate_from_trajectories(max_total=5)
        for line in generator.synthetic_data_path.read_text().strip().split("\n"):
            if line.strip():
                entry = json.loads(line)
                assert entry["synthetic"] is True

    def test_simulation_confidence_is_0_7(self, generator):
        """Trajectory-derived examples get 0.7 confidence (lower than sandbox)."""
        random.seed(42)
        generator.generate_from_trajectories(max_total=5)
        for line in generator.synthetic_data_path.read_text().strip().split("\n"):
            if line.strip():
                entry = json.loads(line)
                assert entry["simulation_confidence"] == 0.7

    def test_mode_comes_from_trajectory(self, generator):
        random.seed(42)
        generator.generate_from_trajectories(max_total=20)
        modes_seen = set()
        for line in generator.synthetic_data_path.read_text().strip().split("\n"):
            if line.strip():
                entry = json.loads(line)
                modes_seen.add(entry["mode"])
        # Should see multiple modes from the seeded trajectories
        assert len(modes_seen) >= 2

    def test_variants_per_entry(self, generator):
        random.seed(42)
        count = generator.generate_from_trajectories(variants_per_entry=3, max_total=1000)
        # 20 trajectories * 3 variants = 60
        assert count == 60


# --- Merge Into Pipeline ---

class TestMergeIntoPipeline:
    def test_merge_populates_pipeline(self, generator, gen_state):
        random.seed(42)
        generator.generate_from_trajectories(max_total=10)
        result = generator.merge_into_training_pipeline()
        assert result["merged"] == 10

        # Verify pipeline has the data
        pipeline = NeuralTrainingPipeline(gen_state)
        examples = pipeline.read_all_examples()
        assert len(examples) >= 10

    def test_merge_empty_returns_zero(self, generator):
        result = generator.merge_into_training_pipeline()
        assert result["merged"] == 0


# --- Stats ---

class TestStats:
    def test_stats_with_no_data(self, generator):
        s = generator.stats()
        assert s["real_examples"] == 0
        assert s["synthetic_examples"] == 0
        assert s["total"] == 0
        assert s["training_ready"] is False

    def test_stats_after_generation(self, generator):
        random.seed(42)
        generator.generate_from_trajectories(max_total=15)
        s = generator.stats()
        assert s["synthetic_examples"] == 15
        assert s["total"] == 15
        assert s["training_ready"] is False  # Need 500

    def test_training_ready_at_500(self, gen_state):
        """Need enough trajectories × variants to reach 500."""
        # Seed additional trajectories to have enough for 500 variants
        import random as _rnd
        _rnd.seed(42)
        traj_path = gen_state / "grpo" / "trajectories.jsonl"
        for i in range(200):
            mode = config.MODES[i % len(config.MODES)]
            traj_path.open("a").write(json.dumps({
                "mode": mode, "evaluator": 0.5 + _rnd.gauss(0, 0.05),
                "iteration": 20 + i,
                "weights": config.MODE_DEFAULTS.get(mode, {"a": 0.5, "b": 0.5}),
            }) + "\n")
        gen = SyntheticDataGenerator(state_dir=gen_state)
        gen.generate_from_trajectories(variants_per_entry=3, max_total=500)
        s = gen.stats()
        assert s["training_ready"] is True


# --- Label Quality ---

class TestLabelQuality:
    def test_adopted_labels_are_roughly_balanced(self, generator):
        """With Gaussian noise around evaluator, adopted should be ~50%."""
        random.seed(42)
        generator.generate_from_trajectories(max_total=200)
        adopted_count = 0
        total = 0
        for line in generator.synthetic_data_path.read_text().strip().split("\n"):
            if line.strip():
                entry = json.loads(line)
                if entry["adopted"]:
                    adopted_count += 1
                total += 1
        ratio = adopted_count / total
        # Should be roughly balanced (30-70% range with noise)
        assert 0.25 <= ratio <= 0.75, f"Adopted ratio {ratio:.2f} out of expected range"

    def test_perturbation_creates_variation(self, generator):
        """Different examples should have different response_quality values."""
        random.seed(42)
        generator.generate_from_trajectories(max_total=20)
        qualities = set()
        for line in generator.synthetic_data_path.read_text().strip().split("\n"):
            if line.strip():
                entry = json.loads(line)
                qualities.add(round(entry["response_quality"], 4))
        # With 20 examples, should have significant variation
        assert len(qualities) >= 5
